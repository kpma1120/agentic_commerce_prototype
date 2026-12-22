import os
import json
from datetime import datetime, timedelta
from typing import Literal, Dict, Any, List
from typing_extensions import TypedDict
from pydantic import BaseModel, Field
from dotenv import load_dotenv

from langchain_ollama import ChatOllama
from langchain_core.prompts import ChatPromptTemplate
from langchain_mcp_adapters.client import MultiServerMCPClient
from langgraph.graph import StateGraph, START, END

load_dotenv()

current_dir = os.path.dirname(os.path.abspath(__file__))
mcp_config_path = os.path.join(current_dir, "mcp.json")
with open(mcp_config_path, "r", encoding="utf-8") as f:
    mcp_json = json.load(f)

mcp_json["commerce_server"]["cwd"] = str(current_dir)
mcp_client = MultiServerMCPClient(mcp_json)

# --- 1. 意圖識別模型 ---
class SearchIntent(BaseModel):
    intent_type: Literal["OUT_OF_SCOPE", "SEARCH", "CANCEL"] = Field(
        description=(
            "用戶意圖分類（請嚴格區分）：\n"
            "- OUT_OF_SCOPE: 與餐廳搜尋或訂位完全無關的話題（如問天氣、股票、閒聊）。\n"
            "- SEARCH: 提出用餐需求、搜尋餐廳，或「改訂」其他時間/地區/人數/菜色（例如：「幫我訂明晚7點...」、「幫我改訂銅鑼灣2位...」）。\n"
            "- CANCEL: 用戶明確表示徹底放棄或取消整個訂位流程，不再繼續（例如：「取消訂餐」、「不訂了」、「算了」）。注意：「改訂」屬於 SEARCH，絕對不是 CANCEL！"
        )
    )
    date: str = Field(
        default="",
        description="用餐日期，必須換算成 YYYY-MM-DD 格式（例如看到「今晚」填今天日期，看到「明晚/明天」填明天日期）。未提及則留空。"
    )
    time: str = Field(
        default="",
        description="用餐時間，必須換算成 HH:MM 24小時制（例如「晚上7點」或「7點」填 '19:00'，「8點半」填 '20:30'，「中午12點」填 '12:00'）。未提及則留空。"
    )
    guests: int = Field(
        default=0,
        description="用餐人數整數（例如「3位」填 3，「兩個人」填 2，「4人」填 4）。若用戶未提及人數則填 0。"
    )
    max_budget: int = Field(
        default=0,
        description="每位最高預算港幣整數（例如「200元內」填 200，「人均150」填 150）。未提及則填 0。"
    )
    district: str = Field(
        default="",
        description="香港地區名稱（例如 '尖沙咀'、'中環'、'銅鑼灣'）。未提及則留空。"
    )
    cuisine: str = Field(
        default="",
        description="菜色類別（例如 '粵菜'、'日本菜'、'西餐'）。未提及則留空。"
    )

# --- 2. 狀態定義 ---
class BookingState(TypedDict):
    user_query: str
    ui_action: str  # "", "CONFIRM_SEARCH", "CANCEL_ACTION"
    action_payload: Dict[str, Any]
    allow_search: bool

    current_stage: str  # IDLE | CONFIRM_SEARCH | SELECT_RESTAURANT
    reply_message: str
    booking_params: Dict[str, Any]
    matched_restaurants: List[Dict[str, Any]]

async def call_tool(tool_name: str, args: Dict[str, Any]) -> Any:
    all_tools = await mcp_client.get_tools()
    allowed = {t.name: t for t in all_tools if t.name in ["search_restaurants", "cancel_booking"]}
    raw = await allowed[tool_name].ainvoke(args)
    
    if isinstance(raw, list) and len(raw) > 0:
        first_item = raw[0]
        if isinstance(first_item, dict) and "text" in first_item:
            raw = first_item["text"]
            
    return json.loads(raw) if isinstance(raw, str) else raw

# --- 3. 路由與處理節點 ---
async def router_node(state: BookingState) -> Dict[str, Any]:
    ui_action = state.get("ui_action", "")
    allow_search = state.get("allow_search", False)
    
    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    tomorrow_str = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    
    params = state.get("booking_params") or {
        "date": tomorrow_str, "time": "19:00", "guests": 2, "max_budget": 1000, "district": "不限", "cuisine": "不限"
    }

    # 按鈕觸發分支
    if ui_action == "CANCEL_ACTION":
        return {"ui_action": "EXEC_CANCEL"}

    if ui_action == "CONFIRM_SEARCH":
        return {"booking_params": state.get("action_payload", params), "ui_action": "EXEC_SEARCH"}

    # 自然語言觸發分支
    user_query = state.get("user_query", "").strip()
    llm = ChatOllama(
        model="qwen3",
        base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
        temperature=0,
        reasoning=False
    )
    structured_llm = llm.with_structured_output(SearchIntent)

    system_prompt = f"""你是中銀智能餐飲助手的意圖分析與參數提取引擎。
【重要時間參考】
- 今天日期是：{today_str}（若用戶說「今晚」、「今天」，date 請填 {today_str}）
- 明天日期是：{tomorrow_str}（若用戶說「明晚」、「明天」，date 請填 {tomorrow_str}）

【提取規則】
1. 區分意圖：
   - 任何「搜尋餐廳」、「訂位」或「改訂其他條件」（如「幫我改訂銅鑼灣2位...」）全部歸類為 `SEARCH`。
   - 只有明確表示「取消訂餐、不訂了」才歸類為 `CANCEL`。
   - 與餐飲無關的話題歸類為 `OUT_OF_SCOPE`。
2. 參數提取要精準：
   - 人數（guests）：看到「3位」必須提取為數字 `3`，看到「2位」提取為 `2`，沒提到才填 `0`。
   - 時間（time）：看到「晚上7點」或「7點」提取為 `'19:00'`，「晚上8點」提取為 `'20:00'`。"""

    prompt = ChatPromptTemplate.from_messages([
        ("system", system_prompt),
        ("user", "{query}")
    ])
    decision: SearchIntent = await (prompt | structured_llm).ainvoke({"query": user_query})

    if decision.intent_type == "OUT_OF_SCOPE":
        return {
            "reply_message": "您好！本智能助手現時只提供**餐廳搜尋及訂位相關功能**。請提供您的具體用餐要求（例如：用餐日期、時間、人數、每位預算及偏好菜色）。",
            "ui_action": "DONE"
        }

    if decision.intent_type == "CANCEL":
        return {"ui_action": "EXEC_CANCEL"}

    if decision.intent_type == "SEARCH":
        # 針對全新或改訂搜尋，未提及的條件一律套用乾淨預設值（地區/菜色=不限，預算=1000，日期=明天，時間=19:00，人數=2）
        merged = {
            "date": decision.date if decision.date else tomorrow_str,
            "time": decision.time if decision.time else "19:00",
            "guests": decision.guests if decision.guests > 0 else 2,
            "max_budget": decision.max_budget if decision.max_budget > 0 else 1000,
            "district": decision.district if decision.district else "不限",
            "cuisine": decision.cuisine if decision.cuisine else "不限"
        }
        if allow_search:
            return {"booking_params": merged, "ui_action": "EXEC_SEARCH"}
        return {
            "booking_params": merged,
            "current_stage": "CONFIRM_SEARCH",
            "reply_message": "已識別您的用餐需求。請在確認或修改您的搜尋條件：",
            "ui_action": "DONE"
        }

    return {"ui_action": "DONE"}

async def tool_exec_node(state: BookingState) -> Dict[str, Any]:
    action = state.get("ui_action", "")

    if action == "EXEC_CANCEL":
        res = await call_tool("cancel_booking", {"reason": "用戶取消搜尋"})
        return {
            "current_stage": "IDLE",
            "booking_params": {},
            "matched_restaurants": [],
            "reply_message": res.get("message", "您已經取消這次餐廳訂位要求。"),
            "ui_action": "DONE"
        }

    if action == "EXEC_SEARCH":
        params = state["booking_params"]
        restaurants = await call_tool("search_restaurants", {
            "district": params.get("district", "不限"),
            "max_budget": params.get("max_budget", 1000),
            "cuisine": params.get("cuisine", "不限")
        })
        if not restaurants:
            return {
                "matched_restaurants": [],
                "current_stage": "CONFIRM_SEARCH",
                "reply_message": "抱歉，找不到完全符合條件的餐廳，請修改條件後重新搜尋：",
                "ui_action": "DONE"
            }
        return {
            "matched_restaurants": restaurants,
            "current_stage": "SELECT_RESTAURANT",
            "reply_message": f"已為您搜尋到 **{len(restaurants)} 家** 符合條件的餐廳：",
            "ui_action": "DONE"
        }

    return {"ui_action": "DONE"}

def route_next(state: BookingState) -> Literal["tool_exec", "__end__"]:
    return "tool_exec" if state.get("ui_action") in ["EXEC_SEARCH", "EXEC_CANCEL"] else "__end__"

def build_graph():
    builder = StateGraph(BookingState)
    builder.add_node("router", router_node)
    builder.add_node("tool_exec", tool_exec_node)
    builder.add_edge(START, "router")
    builder.add_conditional_edges("router", route_next, {"tool_exec": "tool_exec", "__end__": END})
    builder.add_edge("tool_exec", END)
    return builder.compile()

if __name__ == "__main__":
    agent = build_graph()
    png_bytes = agent.get_graph().draw_mermaid_png()
    
    output_path = os.path.join(current_dir, "graph.png")
    with open(output_path, "wb") as f:
        f.write(png_bytes)
        
    print(f"✅ Graph 結構已成功編譯並儲存至: {output_path}")
