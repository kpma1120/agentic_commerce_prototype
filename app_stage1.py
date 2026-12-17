import streamlit as st
import asyncio
import yaml
import pandas as pd
from pathlib import Path
from datetime import datetime, date
from graph_stage1 import build_graph

st.set_page_config(page_title="中銀智能餐飲預訂助手", page_icon="🏦", layout="centered")

BASE_DIR = Path(__file__).parent.absolute()
CONFIG_PATH = BASE_DIR / "config.yaml"
CSV_PATH = BASE_DIR / "restaurants.csv"

def run_async(coro):
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    return loop.run_until_complete(coro)

def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)

def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, allow_unicode=True)

def get_available_districts():
    df = pd.read_csv(CSV_PATH)
    return ["不限"] + sorted(df["district"].dropna().unique().tolist())

WELCOME_MSG = "歡迎使用 **中銀智能餐飲預訂助手**！請告訴我您的用餐要求（例如：「幫我訂明晚 7 點尖沙咀 2 位粵菜，人均 200 元內」）。"

def reset_all():
    st.session_state.messages = [{"role": "assistant", "content": WELCOME_MSG}]
    st.session_state.graph_state = {
        "user_query": "",
        "ui_action": "",
        "action_payload": {},
        "allow_search": st.session_state.config["permissions"]["allow_search"],
        "current_stage": "IDLE",
        "reply_message": "",
        "booking_params": {},
        "matched_restaurants": []
    }
    st.session_state.visible_count = st.session_state.config["settings"].get("top_k", 3)

if "config" not in st.session_state:
    st.session_state.config = load_config()

if "graph_state" not in st.session_state:
    reset_all()

def dispatch(user_query: str = "", ui_action: str = "", payload: dict = None):
    gs = st.session_state.graph_state
    gs["user_query"] = user_query
    gs["ui_action"] = ui_action
    gs["action_payload"] = payload or {}
    gs["allow_search"] = st.session_state.config["permissions"]["allow_search"]

    graph = build_graph()
    new_gs = run_async(graph.ainvoke(gs))
    st.session_state.graph_state = new_gs

    if new_gs.get("reply_message"):
        st.session_state.messages.append({"role": "assistant", "content": new_gs["reply_message"]})
    if new_gs["current_stage"] == "SELECT_RESTAURANT":
        st.session_state.visible_count = st.session_state.config["settings"].get("top_k", 3)

# --- 左側 Sidebar ---
with st.sidebar:
    st.markdown("### 🛡️ 權限設定")
    cfg = st.session_state.config
    curr_allow_search = cfg["permissions"]["allow_search"]
    curr_top_k = cfg["settings"].get("top_k", 3)

    new_allow_search = st.toggle("允許直接搜尋餐廳", value=curr_allow_search)
    new_top_k = st.number_input("每次顯示餐廳數量", min_value=1, max_value=10, value=int(curr_top_k))

    if new_allow_search != curr_allow_search or new_top_k != curr_top_k:
        st.session_state.config["permissions"]["allow_search"] = new_allow_search
        st.session_state.config["settings"]["top_k"] = int(new_top_k)
        save_config(st.session_state.config)
        reset_all()
        st.toast("設定已更新並重設對話！", icon="🔄")
        st.rerun()

# --- 主畫面對話歷史 ---
st.markdown("## 🏦 中銀代理式商務演示 ")
for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])

gs = st.session_state.graph_state
stage = gs["current_stage"]

# --- 卡片 1：用餐要求確認卡 (allow_search: false) ---
if stage == "CONFIRM_SEARCH":
    params = gs["booking_params"]
    districts = get_available_districts()
    cuisines = ["不限", "粵菜", "日本菜", "西餐"]
    times = ["12:00", "12:30", "13:00", "18:00", "18:30", "19:00", "19:30", "20:00", "20:30", "21:00"]

    with st.container(border=True):
        st.markdown("#### 📋 確認用餐要求")
        c1, c2 = st.columns(2)
        with c1:
            try:
                d_val = datetime.strptime(params.get("date", ""), "%Y-%m-%d").date()
            except ValueError:
                d_val = date.today()
            ed_date = st.date_input("用餐日期", value=d_val)
            ed_guests = st.number_input("用餐人數", min_value=1, max_value=20, value=int(params.get("guests") or 2))
            curr_d = params.get("district", "不限")
            ed_dist = st.selectbox("地區", options=districts, index=districts.index(curr_d) if curr_d in districts else 0)
        with c2:
            curr_t = params.get("time") or "19:00"
            if curr_t not in times:
                times.insert(0, curr_t)
            ed_time = st.selectbox("用餐時間", options=times, index=times.index(curr_t))
            ed_budget = st.number_input("每位預算上限 (HKD)", min_value=50, max_value=2000, value=int(params.get("max_budget") or 1000), step=10)
            curr_c = params.get("cuisine", "不限")
            ed_cuis = st.selectbox("菜色", options=cuisines, index=cuisines.index(curr_c) if curr_c in cuisines else 0)

        b1, b2 = st.columns(2)
        with b1:
            if st.button("✅ 確認搜尋", type="primary", use_container_width=True):
                updated = {
                    "date": ed_date.strftime("%Y-%m-%d"),
                    "time": ed_time,
                    "guests": int(ed_guests),
                    "max_budget": int(ed_budget),
                    "district": ed_dist,
                    "cuisine": ed_cuis
                }
                dispatch(ui_action="CONFIRM_SEARCH", payload=updated)
                st.rerun()
        with b2:
            if st.button("❌ 取消", use_container_width=True):
                dispatch(ui_action="CANCEL_ACTION")
                st.rerun()

# --- 卡片 2：餐廳清單卡 (SELECT_RESTAURANT) ---
elif stage == "SELECT_RESTAURANT":
    all_r = gs["matched_restaurants"]
    visible = all_r[:st.session_state.visible_count]
    top_k = st.session_state.config["settings"].get("top_k", 3)

    with st.container(border=True):
        st.markdown(f"#### 🍽️ 推薦餐廳清單（顯示 {len(visible)} / {len(all_r)} 家）")
        for r in visible:
            with st.container(border=True):
                c1, c2 = st.columns([3, 1])
                with c1:
                    st.markdown(f"**#{r['index']} {r['name']}** ⭐ {r['rating']}")
                    st.caption(f"📍 {r['district']} ｜ 🍴 {r['cuisine']} ｜ 💰 人均約 HKD {r['avg_price']}")
                    st.markdown(f"🔒 **預訂訂金：HKD {r['deposit']:.2f}**")
                with c2:
                    st.write("")
                    # 階段一佔位按鈕：按下無效果（待階段二接入 hold_booking）
                    st.button("選擇此餐廳", key=f"sel_{r['id']}", type="primary", use_container_width=True)

        if st.session_state.visible_count < len(all_r):
            if st.button("➕ 顯示更多", use_container_width=True):
                st.session_state.visible_count += top_k
                st.rerun()

# --- 底部對話輸入框 ---
user_text = st.chat_input("請輸入您的用餐要求（或輸入「取消訂餐」）...")
if user_text:
    st.session_state.messages.append({"role": "user", "content": user_text})
    with st.spinner("處理中..."):
        dispatch(user_query=user_text)
    st.rerun()
