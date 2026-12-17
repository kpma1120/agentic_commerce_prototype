from mcp.server.fastmcp import FastMCP
from pathlib import Path
from datetime import datetime, timedelta
from typing import Dict, Any, Union
import pandas as pd
import json
import uuid

# Initialize MCP Server
mcp = FastMCP("Restaurant Booking Assistant")

# Constants
current_dir = Path(__file__).parent.absolute()
RESTAURANTS_CSV = current_dir / "restaurants.csv"

# === Tools ===

@mcp.tool()
def search_restaurants(district: str = "不限", max_budget: int = 1000, cuisine: str = "不限") -> str:
    """
    [Step 1 Tool] Search matching restaurants from the database and return a re-indexed list (index 1, 2, 3...).
    Call this tool when the user initiates a restaurant search or updates their dining preferences.

    Args:
        district: Target Hong Kong district (e.g., '尖沙咀', '中環', '銅鑼灣'). Use '不限' if not specified or unsupported.
        max_budget: Maximum budget per person in HKD as an integer. Default is 1000 if not specified.
        cuisine: Preferred cuisine category (e.g., '粵菜', '日本菜', '西餐'). Use '不限' if not specified or unsupported.
    """
    df = pd.read_csv(RESTAURANTS_CSV)
    
    valid_districts = df["district"].dropna().unique().tolist()
    valid_cuisines = df["cuisine"].dropna().unique().tolist()
    
    clean_district = district.strip() if district else "不限"
    if clean_district in valid_districts:
        df = df[df["district"] == clean_district]
        
    clean_cuisine = cuisine.strip() if cuisine else "不限"
    if clean_cuisine in valid_cuisines:
        df = df[df["cuisine"] == clean_cuisine]
        
    budget_limit = max_budget if (max_budget and max_budget > 0) else 1000
    df = df[df["avg_price"] <= budget_limit]
        
    if df.empty:
        return json.dumps([], ensure_ascii=False)
        
    sorted_df = df.sort_values(by="rating", ascending=False).reset_index(drop=True)
    sorted_df.insert(0, "index", sorted_df.index + 1)
    return sorted_df.to_json(orient="records", force_ascii=False)

@mcp.tool()
def hold_booking(
    restaurant: Union[Dict[str, Any], str],
    date: str,
    time: str,
    guests: int,
    hold_minutes: int = 10
) -> str:
    """
    [Step 2 Tool] Place a temporary unpaid table reservation for a chosen restaurant.
    Call this tool ONLY AFTER search results are displayed and the user selects a specific restaurant to reserve.

    Args:
        restaurant: The selected restaurant dictionary object (or JSON string) retrieved from the search results list.
        date: Reservation date in YYYY-MM-DD format from the confirmed dining parameters.
        time: Reservation time in HH:MM 24-hour format from the confirmed dining parameters.
        guests: Number of diners as an integer from the confirmed dining parameters.
        hold_minutes: Duration in minutes to hold the table before payment expires (default is 10).
    """
    if isinstance(restaurant, str):
        restaurant = json.loads(restaurant)
        
    expire_ts = (datetime.now() + timedelta(minutes=hold_minutes)).timestamp()
    
    hold_result = {
        "status": "HELD_UNPAID",
        "hold_id": f"HOLD-{uuid.uuid4().hex[:6].upper()}",
        "restaurant": restaurant,
        "date": date,
        "time": time,
        "guests": guests,
        "deposit_amount": float(restaurant.get("deposit", 0.0)),
        "hold_minutes": hold_minutes,
        "expire_timestamp": expire_ts,
        "payment_card": "中銀信用卡 Visa •••• 2388",
        "payment_purpose": "餐廳訂座訂金（可全額抵扣當日餐費）"
    }
    return json.dumps(hold_result, ensure_ascii=False)

@mcp.tool()
def execute_payment(hold_result: Union[Dict[str, Any], str]) -> str:
    """
    [Step 3 Tool] Finalize the deposit payment for an existing held reservation and generate an instant receipt.
    Call this tool ONLY AFTER `hold_booking` has been completed and the user initiates or confirms payment.

    Args:
        hold_result: The reservation hold dictionary object (or JSON string) returned by `hold_booking`.
    """
    if isinstance(hold_result, str):
        hold_result = json.loads(hold_result)
        
    restaurant_info = hold_result.get("restaurant", {})
    receipt = {
        "status": "PAID_CONFIRMED",
        "transaction_id": f"BOC-{uuid.uuid4().hex[:8].upper()}",
        "hold_id": hold_result.get("hold_id", ""),
        "merchant": restaurant_info.get("name", "未知商戶"),
        "district": restaurant_info.get("district", ""),
        "date": hold_result.get("date", ""),
        "time": hold_result.get("time", ""),
        "guests": hold_result.get("guests", 2),
        "amount": float(hold_result.get("deposit_amount", 0.0)),
        "currency": "HKD",
        "payment_method": hold_result.get("payment_card", "中銀信用卡 Visa •••• 2388"),
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }
    return json.dumps(receipt, ensure_ascii=False)

@mcp.tool()
def cancel_booking(reason: str = "用戶主動取消") -> str:
    """
    [Utility Tool] Cancel the current restaurant booking session and reset the conversation state.
    Call this tool whenever the user explicitly asks to cancel, abort, or give up the current reservation.

    Args:
        reason: Brief reason for cancellation (default is '用戶主動取消').
    """
    result = {
        "status": "CANCELLED",
        "reason": reason,
        "message": "您已經取消這次餐廳訂位要求，對話已重設為初始狀態。"
    }
    return json.dumps(result, ensure_ascii=False)

if __name__ == "__main__":
    mcp.run(transport="stdio")
