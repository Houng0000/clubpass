"""
校園社團活動報名與 QR Code 簽到系統 (ClubPass) — FastAPI 完整互動網頁與 API 伺服器
啟動方式：python app.py  (預設開啟 http://127.0.0.1:8000)
"""
import base64
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field
import uvicorn

from club_system import (
    CapacityFullError,
    ClubEventService,
    ClubSystemError,
    DuplicateCheckInError,
    DuplicateEventError,
    DuplicateRegistrationError,
    InvalidTicketError,
    UncheckedInCertificationError,
    UnpaidCheckInError,
    calculate_ticket_fee,
)

HERE = Path(__file__).parent
DB_PATH = HERE / "clubpass.db"
STATIC_INDEX = HERE / "static" / "index.html"

app = FastAPI(
    title="ClubPass 校園社團活動報名與 QR Code 簽到系統",
    version="2.0.0",
    description="支援多活動管理、名額鎖定、社員/早鳥計價、QR Code 票券生成、現場掃碼/學號點名核銷、防弊攔截、時數認證與 CSV 報表匯出。",
)


def seed_demo_data(svc: ClubEventService) -> None:
    """預載三場校園社團示範活動與典型狀態資料（已簽到 / 已繳費待簽到 / 未繳費 / 免費活動）"""
    svc.create_event(
        "DANCE2026",
        "熱舞社期末成果發表會",
        max_capacity=50,
        base_fee=200,
        event_date="2026-12-30 18:30",
        location="任垣樓國際會議廳",
        credit_hours=2.0,
        registration_deadline="2026-12-29",
    )
    r1 = svc.register_student(
        "DANCE2026", "S1120308", "陳冠宇", "guanyu@pu.edu.tw", is_member=True, is_early_bird=True, payment_last5="48291"
    )
    svc.confirm_payment(r1.token)
    svc.check_in(r1.token)
    svc.certify_hours(r1.token)

    r2 = svc.register_student(
        "DANCE2026", "S1120412", "林品妍", "pinyan@pu.edu.tw", is_member=True, is_early_bird=False, payment_last5="90315"
    )
    svc.confirm_payment(r2.token)

    # 未繳費範例：方便現場 Demo 測試「未繳費闖關被攔截 -> 現場補繳 -> 掃碼放行」
    svc.register_student(
        "DANCE2026", "S1120521", "王大明", "daming@pu.edu.tw", is_member=False, is_early_bird=True
    )

    r4 = svc.register_student(
        "DANCE2026", "S1120619", "張雅婷", "yating@pu.edu.tw", is_member=False, is_early_bird=False
    )
    svc.confirm_payment(r4.token)
    svc.check_in(r4.token)

    svc.create_event(
        "CAMP2026",
        "資院迎新宿營說明會",
        max_capacity=40,
        base_fee=500,
        event_date="2027-01-05 14:00",
        location="主顧樓 312 教室",
        credit_hours=3.0,
        registration_deadline="2027-01-03",
    )
    c1 = svc.register_student("CAMP2026", "S1130101", "李承翰", "chenghan@pu.edu.tw", is_member=True, is_early_bird=True)
    svc.confirm_payment(c1.token)

    svc.create_event(
        "TALK2026",
        "業師職涯實戰講座（免費活動）",
        max_capacity=100,
        base_fee=0,
        event_date="2027-01-08 13:30",
        location="伯鐸樓小劇場",
        credit_hours=2.0,
        registration_deadline="2027-01-07",
    )
    t1 = svc.register_student("TALK2026", "S1120599", "黃郁文", "yuwen@pu.edu.tw", is_member=False, is_early_bird=False)
    svc.check_in(t1.token)


service = ClubEventService(db_path=DB_PATH)
if not service.events:
    seed_demo_data(service)


# =====================================================================
# Request Models
# =====================================================================
class EventCreateRequest(BaseModel):
    event_id: str = Field(..., min_length=2, max_length=32)
    title: str = Field(..., min_length=1, max_length=120)
    max_capacity: int = Field(50, ge=1, le=500)
    base_fee: int = Field(200, ge=0)
    event_date: str = ""
    location: str = ""
    credit_hours: float = Field(2.0, ge=0, le=24)
    registration_deadline: str = ""


class RegisterRequest(BaseModel):
    student_id: str
    student_name: str
    email: str
    is_member: bool = False
    is_early_bird: bool = False
    payment_last5: str = ""


class PaymentRequest(BaseModel):
    token: str
    payment_last5: str = ""


class CheckInRequest(BaseModel):
    token: Optional[str] = None
    event_id: Optional[str] = None
    student_id: Optional[str] = None


class TokenRequest(BaseModel):
    token: str


def _encode_qr_b64(token: str) -> str:
    return base64.b64encode(service.generate_qrcode_png_bytes(token)).decode("ascii")


def _default_event_id() -> str:
    if "DANCE2026" in service.events:
        return "DANCE2026"
    if service.events:
        return next(iter(service.events.keys()))
    raise HTTPException(status_code=404, detail="目前尚未建立任何活動")


# =====================================================================
# 活動與總覽 API
# =====================================================================
@app.get("/api/events")
def api_list_events():
    return {"events": service.list_events()}


@app.post("/api/events")
def api_create_event(req: EventCreateRequest):
    try:
        evt = service.create_event(
            event_id=req.event_id,
            title=req.title,
            max_capacity=req.max_capacity,
            base_fee=req.base_fee,
            event_date=req.event_date,
            location=req.location,
            credit_hours=req.credit_hours,
            registration_deadline=req.registration_deadline,
            exist_ok=False,
        )
        return {"message": f"活動「{evt.title}」建立成功", "event": service.get_attendance_summary(evt.event_id)}
    except (DuplicateEventError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/summary")
def api_summary_default():
    """相容舊版 API：取得預設活動統計"""
    return service.get_attendance_summary(_default_event_id())


@app.get("/api/events/{event_id}/summary")
def api_event_summary(event_id: str):
    try:
        return service.get_attendance_summary(event_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/events/{event_id}/fee-preview")
def api_fee_preview(
    event_id: str,
    is_member: bool = False,
    is_early_bird: bool = False,
):
    try:
        evt = service.get_event(event_id)
        fee = calculate_ticket_fee(evt.base_fee, is_member=is_member, is_early_bird=is_early_bird)
        return {"base_fee": evt.base_fee, "fee": fee, "is_free": fee == 0}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# =====================================================================
# 報名、查詢與名單管理 API
# =====================================================================
@app.get("/api/events/{event_id}/registrations")
def api_list_registrations(
    event_id: str,
    search: str = Query(default=""),
    status: str = Query(default="all"),
):
    try:
        return {
            "summary": service.get_attendance_summary(event_id),
            "registrations": service.list_registrations(event_id, search=search, status=status),
        }
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/register")
def api_register_default(req: RegisterRequest):
    """相容舊版 API：報名預設活動"""
    return api_register_event(_default_event_id(), req)


@app.post("/api/events/{event_id}/register")
def api_register_event(event_id: str, req: RegisterRequest):
    try:
        reg = service.register_student(
            event_id=event_id,
            student_id=req.student_id,
            student_name=req.student_name,
            email=req.email,
            is_member=req.is_member,
            is_early_bird=req.is_early_bird,
            payment_last5=req.payment_last5,
        )
        return {
            "message": "報名成功！已生成專屬 QR Code 入場憑證",
            "registration": reg.to_dict(),
            "qr_base64": _encode_qr_b64(reg.token),
        }
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (CapacityFullError, DuplicateRegistrationError, ClubSystemError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/events/{event_id}/registrations/{student_id}")
def api_cancel_registration(event_id: str, student_id: str):
    try:
        reg = service.cancel_registration(event_id, student_id)
        return {"message": f"已取消 {reg.student_name}（{reg.student_id}）的報名並釋出名額"}
    except (KeyError, InvalidTicketError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/events/{event_id}/ticket/{student_id}")
def api_lookup_ticket(event_id: str, student_id: str):
    try:
        reg = service.find_registration(event_id, student_id)
        evt = service.get_event(event_id)
        return {
            "event_title": evt.title,
            "event_date": evt.event_date,
            "location": evt.location,
            "credit_hours": evt.credit_hours,
            "registration": reg.to_dict(),
            "qr_base64": _encode_qr_b64(reg.token),
        }
    except (KeyError, InvalidTicketError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/qrcode/{token}.png")
def api_qrcode_png(token: str):
    try:
        png_bytes = service.generate_qrcode_png_bytes(token)
        return Response(content=png_bytes, media_type="image/png")
    except InvalidTicketError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# =====================================================================
# 繳費核銷、現場掃碼／學號簽到、時數認證與匯出 API
# =====================================================================
@app.post("/api/pay")
def api_pay(req: PaymentRequest):
    try:
        reg = service.confirm_payment(req.token, payment_last5=req.payment_last5)
        return {"message": f"已完成 {reg.student_name} 的繳費核銷（NT$ {reg.fee}）", "registration": reg.to_dict()}
    except (ClubSystemError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/checkin")
def api_checkin(req: CheckInRequest):
    try:
        if req.token and req.token.strip():
            raw = req.token.strip()
            # 若使用者在單一輸入框直接輸入學號而非 CLUB-... Token，且帶有 event_id，自動轉為學號點名
            if not raw.upper().startswith("CLUB-") and req.event_id:
                reg = service.check_in_by_student_id(req.event_id, raw)
            else:
                reg = service.check_in(raw)
        elif req.event_id and req.student_id:
            reg = service.check_in_by_student_id(req.event_id, req.student_id)
        else:
            raise HTTPException(status_code=400, detail="請提供 QR Code 憑證 Token 或學號")

        return {
            "status": "OK",
            "message": f"簽到成功！歡迎 {reg.student_name}（{reg.student_id}）入場",
            "registration": reg.to_dict(),
        }
    except UnpaidCheckInError as exc:
        # 附帶該筆報名資料與 token，方便現場簽到台提供「一鍵收款補繳」快捷按鈕
        reg = None
        if req.token and req.token.strip() in service.tokens:
            reg = service.tokens[req.token.strip()].to_dict()
        elif req.event_id and (req.student_id or req.token):
            try:
                reg = service.find_registration(req.event_id, (req.student_id or req.token or "").strip()).to_dict()
            except Exception:
                reg = None
        return JSONResponse(
            status_code=400,
            content={"detail": str(exc), "error_code": "UNPAID", "registration": reg},
        )
    except DuplicateCheckInError as exc:
        return JSONResponse(
            status_code=400,
            content={"detail": str(exc), "error_code": "DUPLICATE"},
        )
    except InvalidTicketError as exc:
        return JSONResponse(
            status_code=400,
            content={"detail": str(exc), "error_code": "INVALID"},
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/checkin/undo")
def api_undo_checkin(req: TokenRequest):
    try:
        reg = service.undo_check_in(req.token)
        return {"message": f"已撤銷 {reg.student_name} 的簽到紀錄", "registration": reg.to_dict()}
    except ClubSystemError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/certify")
def api_certify_hours(req: TokenRequest):
    try:
        reg = service.certify_hours(req.token)
        return {"message": f"已核發 {reg.student_name} 活動認證時數", "registration": reg.to_dict()}
    except (UncheckedInCertificationError, ClubSystemError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/events/{event_id}/certify-all")
def api_certify_all(event_id: str):
    try:
        count = service.certify_all_checked_in(event_id)
        return {"message": f"批次核發完成：本次新增認證 {count} 位已簽到參加者", "newly_certified": count}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/events/{event_id}/export.csv")
def api_export_csv(event_id: str):
    try:
        csv_content = service.export_attendance_csv(event_id)
        filename = quote(f"ClubPass_{event_id}_出席名單.csv")
        return Response(
            content=csv_content.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/demo/reset")
def api_reset_demo():
    service.reset_all_data()
    seed_demo_data(service)
    return {"message": "已重置為預設示範活動與測試名單", "events": service.list_events()}


# =====================================================================
# 前端互動單頁應用入口
# =====================================================================
@app.get("/", response_class=HTMLResponse)
def index():
    if STATIC_INDEX.exists():
        return HTMLResponse(STATIC_INDEX.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>ClubPass</h1><p>找不到 static/index.html，請檢查檔案完整性。</p>", status_code=500)


def _pick_available_port(preferred_ports=(8000, 8001, 8080, 8088)) -> int:
    import socket

    for port in preferred_ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 8090


if __name__ == "__main__":
    import os
    import sys
    import threading
    import webbrowser

    port_env = os.environ.get("CLUBPASS_PORT")
    port = int(port_env) if port_env else _pick_available_port()
    url = f"http://127.0.0.1:{port}"
    print("============================================================")
    print("  ClubPass 校園社團活動報名與 QR Code 簽到系統已啟動")
    print(f"  請用瀏覽器開啟：{url}")
    print(f"  API 互動文件：  {url}/docs")
    print("============================================================")
    if "--open" in sys.argv:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=port)
