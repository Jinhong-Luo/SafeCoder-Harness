"""美站已申请的在途延误退款工单。仅分流，不执行或承诺退款。

依据 TikTok Shop US 2026-11-23 版 Handling Returns and Refunds。
https://seller-us.tiktok.com/university/essay?knowledge_id=3253210454181634
"""


def route_delay(
    *,
    market: str | None = None,
    fulfillment: str | None = None,
    status: str | None = None,
    days_past_eta: int | None = None,
    electronic: bool | None = None,
    usd_cents: int | None = None,
) -> str:
    """按超过预计送达日的日历天数和订单美分金额分流，商家审核期限按工作日计。"""
    if market != "US" or status != "IN_TRANSIT":
        return "MANUAL"
    if fulfillment == "FBT":
        return "PLATFORM_SUPPORT"
    if fulfillment not in ("SELLER", "TIKTOK_SHIPPING"):
        return "MANUAL"
    # 显式排除布尔值，避免把 True 当成 1 天或 1 美分。
    if type(days_past_eta) is not int or days_past_eta < 0:
        return "MANUAL"
    if days_past_eta < 6:
        return "CHECK_TRACKING"
    if type(electronic) is not bool or type(usd_cents) is not int or usd_cents <= 0:
        return "MANUAL"
    if usd_cents > 10_000:
        return "SELLER_REVIEW_4D"
    if electronic and usd_cents > 6_000:
        return "SELLER_REVIEW_2D"
    return "CHECK_PLATFORM"
