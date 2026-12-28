"""
校園社團活動報名與 QR Code 簽到系統 (ClubPass) — 核心業務邏輯與 SQLite 持久化模組
對應規格書：
- US-01 ~ US-06（活動名額上限控管、線上報名驗證、社員/早鳥計價、唯一憑證與 QR 產碼、防弊簽到核銷、即時出席率統計）
- 課程規格補充（1116.pdf p.40）：繳費核銷（含匯款末五碼）、課外組時數認證、CSV 出席報表匯出
"""
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import datetime
from io import BytesIO, StringIO
from pathlib import Path
import csv
import hashlib
import re
import sqlite3
from typing import Dict, List, Optional, Union
import qrcode


class ClubSystemError(Exception):
    """系統業務邏輯例外基底類別"""


class CapacityFullError(ClubSystemError):
    """活動名額已滿"""


class DuplicateRegistrationError(ClubSystemError):
    """同一學號重複報名同一活動"""


class DuplicateEventError(ClubSystemError):
    """活動編號已存在"""


class UnpaidCheckInError(ClubSystemError):
    """尚未完成繳費即嘗試簽到"""


class DuplicateCheckInError(ClubSystemError):
    """同一 QR Code 憑證重複刷碼簽到"""


class InvalidTicketError(ClubSystemError):
    """無效或偽造之簽到憑證"""


class UncheckedInCertificationError(ClubSystemError):
    """尚未完成簽到即嘗試核發活動時數"""


STUDENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9]{6,12}$")
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
EVENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{2,32}$")


def calculate_ticket_fee(base_fee: int, is_member: bool, is_early_bird: bool) -> int:
    """
    計算活動應繳報名費（對應 US-03）：
    - 基本票價不可為負數
    - 社員享有 8 折優惠（四捨五入至整數）
    - 早鳥報名再折抵 50 元
    - 最低應繳金額保底為 0 元（絕不出現負數金額）
    """
    if base_fee < 0:
        raise ValueError("基本票價不可小於 0 元")
    fee = round(base_fee * 0.8) if is_member else base_fee
    if is_early_bird:
        fee -= 50
    return max(0, int(fee))


@dataclass
class Registration:
    event_id: str
    student_id: str
    student_name: str
    email: str
    is_member: bool
    is_early_bird: bool
    fee: int
    token: str
    is_paid: bool = False
    is_checked_in: bool = False
    checked_in_at: Optional[str] = None
    registered_at: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    paid_at: Optional[str] = None
    payment_last5: str = ""
    hours_certified: bool = False
    certified_at: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ClubEvent:
    event_id: str
    title: str
    max_capacity: int
    base_fee: int
    event_date: str = ""
    location: str = ""
    credit_hours: float = 2.0
    registration_deadline: str = ""
    created_at: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    registrations: Dict[str, Registration] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # 邊界值檢查：社團單場活動名額上限規定為 1 ~ 500 人
        if not (1 <= self.max_capacity <= 500):
            raise ValueError("活動名額上限必須介於 1 至 500 人之間")
        if self.base_fee < 0:
            raise ValueError("活動基本票價不可為負數")
        if self.credit_hours < 0 or self.credit_hours > 24:
            raise ValueError("認證時數必須介於 0 至 24 小時之間")

    @property
    def registered_count(self) -> int:
        return len(self.registrations)

    @property
    def remaining_seats(self) -> int:
        return self.max_capacity - self.registered_count

    @property
    def paid_count(self) -> int:
        return sum(1 for r in self.registrations.values() if r.is_paid)

    @property
    def checked_in_count(self) -> int:
        return sum(1 for r in self.registrations.values() if r.is_checked_in)

    @property
    def certified_count(self) -> int:
        return sum(1 for r in self.registrations.values() if r.hours_certified)

    @property
    def total_collected_fee(self) -> int:
        return sum(r.fee for r in self.registrations.values() if r.is_paid)

    @property
    def total_expected_fee(self) -> int:
        return sum(r.fee for r in self.registrations.values())


class ClubEventService:
    """
    社團活動報名、繳費核銷、QR Code 簽到與時數認證服務。
    - `db_path=None`：純記憶體模式（完整相容單元／整合測試）
    - `db_path="clubpass.db"`：啟用 SQLite 持久化，重啟不遺失資料
    """

    def __init__(self, db_path: Optional[Union[str, Path]] = None) -> None:
        self.db_path: Optional[Path] = Path(db_path) if db_path is not None else None
        self.events: Dict[str, ClubEvent] = {}
        self.tokens: Dict[str, Registration] = {}
        if self.db_path is not None:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._init_db()
            self._load_from_db()

    # ------------------------------------------------------------------
    # SQLite 持久化內部輔助方法
    # ------------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        assert self.db_path is not None
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS events (
                    event_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    max_capacity INTEGER NOT NULL,
                    base_fee INTEGER NOT NULL,
                    event_date TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    credit_hours REAL NOT NULL DEFAULT 2.0,
                    registration_deadline TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS registrations (
                    token TEXT PRIMARY KEY,
                    event_id TEXT NOT NULL,
                    student_id TEXT NOT NULL,
                    student_name TEXT NOT NULL,
                    email TEXT NOT NULL,
                    is_member INTEGER NOT NULL,
                    is_early_bird INTEGER NOT NULL,
                    fee INTEGER NOT NULL,
                    is_paid INTEGER NOT NULL DEFAULT 0,
                    is_checked_in INTEGER NOT NULL DEFAULT 0,
                    checked_in_at TEXT,
                    registered_at TEXT NOT NULL,
                    paid_at TEXT,
                    payment_last5 TEXT NOT NULL DEFAULT '',
                    hours_certified INTEGER NOT NULL DEFAULT 0,
                    certified_at TEXT,
                    UNIQUE(event_id, student_id),
                    FOREIGN KEY (event_id) REFERENCES events(event_id) ON DELETE CASCADE
                );
                """
            )

    def _load_from_db(self) -> None:
        self.events.clear()
        self.tokens.clear()
        with closing(self._connect()) as conn:
            event_rows = conn.execute("SELECT * FROM events ORDER BY created_at ASC").fetchall()
            for row in event_rows:
                evt = ClubEvent(
                    event_id=row["event_id"],
                    title=row["title"],
                    max_capacity=row["max_capacity"],
                    base_fee=row["base_fee"],
                    event_date=row["event_date"],
                    location=row["location"],
                    credit_hours=row["credit_hours"],
                    registration_deadline=row["registration_deadline"],
                    created_at=row["created_at"],
                )
                self.events[evt.event_id] = evt

            reg_rows = conn.execute("SELECT * FROM registrations ORDER BY registered_at ASC").fetchall()
            for row in reg_rows:
                reg = Registration(
                    event_id=row["event_id"],
                    student_id=row["student_id"],
                    student_name=row["student_name"],
                    email=row["email"],
                    is_member=bool(row["is_member"]),
                    is_early_bird=bool(row["is_early_bird"]),
                    fee=row["fee"],
                    token=row["token"],
                    is_paid=bool(row["is_paid"]),
                    is_checked_in=bool(row["is_checked_in"]),
                    checked_in_at=row["checked_in_at"],
                    registered_at=row["registered_at"],
                    paid_at=row["paid_at"],
                    payment_last5=row["payment_last5"] or "",
                    hours_certified=bool(row["hours_certified"]),
                    certified_at=row["certified_at"],
                )
                if reg.event_id in self.events:
                    self.events[reg.event_id].registrations[reg.student_id] = reg
                    self.tokens[reg.token] = reg

    def _save_event(self, event: ClubEvent) -> None:
        if self.db_path is None:
            return
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO events (
                    event_id, title, max_capacity, base_fee, event_date,
                    location, credit_hours, registration_deadline, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    event.title,
                    event.max_capacity,
                    event.base_fee,
                    event.event_date,
                    event.location,
                    event.credit_hours,
                    event.registration_deadline,
                    event.created_at,
                ),
            )

    def _save_registration(self, reg: Registration) -> None:
        if self.db_path is None:
            return
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO registrations (
                    token, event_id, student_id, student_name, email,
                    is_member, is_early_bird, fee, is_paid, is_checked_in,
                    checked_in_at, registered_at, paid_at, payment_last5,
                    hours_certified, certified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    reg.token,
                    reg.event_id,
                    reg.student_id,
                    reg.student_name,
                    reg.email,
                    int(reg.is_member),
                    int(reg.is_early_bird),
                    reg.fee,
                    int(reg.is_paid),
                    int(reg.is_checked_in),
                    reg.checked_in_at,
                    reg.registered_at,
                    reg.paid_at,
                    reg.payment_last5,
                    int(reg.hours_certified),
                    reg.certified_at,
                ),
            )

    def reset_all_data(self) -> None:
        """清空所有活動與報名資料（用於示範重置）"""
        self.events.clear()
        self.tokens.clear()
        if self.db_path is not None:
            with closing(self._connect()) as conn, conn:
                conn.execute("DELETE FROM registrations")
                conn.execute("DELETE FROM events")

    # ------------------------------------------------------------------
    # 活動管理 (US-01)
    # ------------------------------------------------------------------
    def create_event(
        self,
        event_id: str,
        title: str,
        max_capacity: int = 50,
        base_fee: int = 200,
        event_date: str = "",
        location: str = "",
        credit_hours: float = 2.0,
        registration_deadline: str = "",
        exist_ok: bool = True,
    ) -> ClubEvent:
        event_id_clean = event_id.strip().upper()
        if not EVENT_ID_PATTERN.match(event_id_clean):
            raise ValueError("活動編號格式錯誤（需為 2~32 碼英數字、底線或連字號）")
        if not title or not title.strip():
            raise ValueError("活動名稱不可為空白")
        if not exist_ok and event_id_clean in self.events:
            raise DuplicateEventError(f"活動編號 {event_id_clean} 已存在，請更換編號")

        event = ClubEvent(
            event_id=event_id_clean,
            title=title.strip(),
            max_capacity=max_capacity,
            base_fee=base_fee,
            event_date=event_date.strip(),
            location=location.strip(),
            credit_hours=float(credit_hours),
            registration_deadline=registration_deadline.strip(),
        )
        self.events[event_id_clean] = event
        self._save_event(event)
        return event

    def get_event(self, event_id: str) -> ClubEvent:
        key = event_id.strip().upper()
        if key not in self.events:
            raise KeyError(f"找不到活動編號：{event_id}")
        return self.events[key]

    def list_events(self) -> List[dict]:
        return [self.get_attendance_summary(eid) for eid in self.events]

    # ------------------------------------------------------------------
    # 線上報名與計價 (US-02, US-03, US-04)
    # ------------------------------------------------------------------
    def register_student(
        self,
        event_id: str,
        student_id: str,
        student_name: str,
        email: str,
        is_member: bool = False,
        is_early_bird: bool = False,
        payment_last5: str = "",
    ) -> Registration:
        event = self.get_event(event_id)

        student_id_clean = student_id.strip().upper()
        if not STUDENT_ID_PATTERN.match(student_id_clean):
            raise ValueError("學號格式錯誤（需為 6~12 碼英數字）")
        if not student_name or not student_name.strip():
            raise ValueError("姓名為必填欄位")
        if not EMAIL_PATTERN.match(email.strip()):
            raise ValueError("Email 格式不正確")

        last5_clean = payment_last5.strip()
        if last5_clean and not re.match(r"^[0-9]{5}$", last5_clean):
            raise ValueError("匯款帳號末五碼需為 5 位數字")

        if student_id_clean in event.registrations:
            raise DuplicateRegistrationError(f"學號 {student_id_clean} 已報名過本活動")

        if event.remaining_seats <= 0:
            raise CapacityFullError(f"活動「{event.title}」名額已滿（上限 {event.max_capacity} 人）")

        fee = calculate_ticket_fee(event.base_fee, is_member=is_member, is_early_bird=is_early_bird)
        digest = hashlib.sha256(f"{event.event_id}:{student_id_clean}".encode("utf-8")).hexdigest()[:8].upper()
        token = f"CLUB-{event.event_id}-{student_id_clean}-{digest}"
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        auto_paid = fee == 0

        reg = Registration(
            event_id=event.event_id,
            student_id=student_id_clean,
            student_name=student_name.strip(),
            email=email.strip(),
            is_member=is_member,
            is_early_bird=is_early_bird,
            fee=fee,
            token=token,
            is_paid=auto_paid,  # 0 元免費活動自動視為已完款
            registered_at=now_str,
            paid_at=now_str if auto_paid else None,
            payment_last5=last5_clean,
        )
        event.registrations[student_id_clean] = reg
        self.tokens[token] = reg
        self._save_registration(reg)
        return reg

    def cancel_registration(self, event_id: str, student_id: str) -> Registration:
        event = self.get_event(event_id)
        sid = student_id.strip().upper()
        if sid not in event.registrations:
            raise InvalidTicketError(f"活動 {event.event_id} 查無學號 {sid} 的報名紀錄")
        reg = event.registrations.pop(sid)
        self.tokens.pop(reg.token, None)
        if self.db_path is not None:
            with closing(self._connect()) as conn, conn:
                conn.execute("DELETE FROM registrations WHERE token = ?", (reg.token,))
        return reg

    def find_registration(self, event_id: str, student_id: str) -> Registration:
        event = self.get_event(event_id)
        sid = student_id.strip().upper()
        if sid not in event.registrations:
            raise InvalidTicketError(f"活動 {event.event_id} 查無學號 {sid} 的報名憑證")
        return event.registrations[sid]

    # ------------------------------------------------------------------
    # 繳費核銷與 QR Code 產出 (US-04)
    # ------------------------------------------------------------------
    def confirm_payment(self, token: str, payment_last5: str = "") -> Registration:
        token_clean = token.strip()
        if token_clean not in self.tokens:
            raise InvalidTicketError("查無此報名憑證，無法核銷繳費")
        reg = self.tokens[token_clean]
        last5_clean = payment_last5.strip()
        if last5_clean and not re.match(r"^[0-9]{5}$", last5_clean):
            raise ValueError("匯款帳號末五碼需為 5 位數字")
        reg.is_paid = True
        reg.paid_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if last5_clean:
            reg.payment_last5 = last5_clean
        self._save_registration(reg)
        return reg

    def generate_qrcode_png_bytes(self, token: str) -> bytes:
        token_clean = token.strip()
        if token_clean not in self.tokens:
            raise InvalidTicketError("無效憑證，無法產生 QR Code")
        qr = qrcode.QRCode(version=1, box_size=8, border=2)
        qr.add_data(token_clean)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#0f172a", back_color="white")
        buf = BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def generate_qrcode_image(self, token: str, output_path: Path) -> Path:
        png_bytes = self.generate_qrcode_png_bytes(token)
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(png_bytes)
        return output_path

    # ------------------------------------------------------------------
    # 現場掃碼／學號點名簽到核銷 (US-05)
    # ------------------------------------------------------------------
    def check_in(self, token: str) -> Registration:
        token_clean = token.strip()
        if token_clean not in self.tokens:
            raise InvalidTicketError("無效或偽造的簽到 QR Code 憑證")
        reg = self.tokens[token_clean]
        if not reg.is_paid:
            raise UnpaidCheckInError(f"社員 {reg.student_name} 尚有應繳費用 {reg.fee} 元未核銷，禁止簽到")
        if reg.is_checked_in:
            raise DuplicateCheckInError(f"此憑證已於 {reg.checked_in_at} 簽到過，系統已攔截重複入場")

        reg.is_checked_in = True
        reg.checked_in_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._save_registration(reg)
        return reg

    def check_in_by_student_id(self, event_id: str, student_id: str) -> Registration:
        """現場忘帶手機時，支援幹部以學號手動點名（仍嚴格檢查繳費與防重複簽到）"""
        reg = self.find_registration(event_id, student_id)
        return self.check_in(reg.token)

    def undo_check_in(self, token: str) -> Registration:
        """幹部誤觸時可撤銷簽到狀態（同步撤銷時數認證）"""
        token_clean = token.strip()
        if token_clean not in self.tokens:
            raise InvalidTicketError("查無此報名憑證")
        reg = self.tokens[token_clean]
        reg.is_checked_in = False
        reg.checked_in_at = None
        reg.hours_certified = False
        reg.certified_at = None
        self._save_registration(reg)
        return reg

    # ------------------------------------------------------------------
    # 課外組活動時數認證 (1116.pdf p.40)
    # ------------------------------------------------------------------
    def certify_hours(self, token: str) -> Registration:
        token_clean = token.strip()
        if token_clean not in self.tokens:
            raise InvalidTicketError("查無此報名憑證，無法核發時數")
        reg = self.tokens[token_clean]
        if not reg.is_checked_in:
            raise UncheckedInCertificationError(f"{reg.student_name} 尚未完成現場簽到，無法核發活動時數")
        reg.hours_certified = True
        reg.certified_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._save_registration(reg)
        return reg

    def certify_all_checked_in(self, event_id: str) -> int:
        """批次為該場活動所有「已簽到但尚未核發時數」的參加者核發認證時數"""
        event = self.get_event(event_id)
        count = 0
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for reg in event.registrations.values():
            if reg.is_checked_in and not reg.hours_certified:
                reg.hours_certified = True
                reg.certified_at = now_str
                self._save_registration(reg)
                count += 1
        return count

    # ------------------------------------------------------------------
    # 即時出席統計、名單查詢與 CSV 報表匯出 (US-06)
    # ------------------------------------------------------------------
    def get_attendance_summary(self, event_id: str) -> dict:
        event = self.get_event(event_id)
        rate = (event.checked_in_count / event.registered_count * 100.0) if event.registered_count else 0.0
        return {
            "event_id": event.event_id,
            "title": event.title,
            "max_capacity": event.max_capacity,
            "base_fee": event.base_fee,
            "event_date": event.event_date,
            "location": event.location,
            "credit_hours": event.credit_hours,
            "registration_deadline": event.registration_deadline,
            "registered": event.registered_count,
            "remaining": event.remaining_seats,
            "paid": event.paid_count,
            "unpaid": event.registered_count - event.paid_count,
            "checked_in": event.checked_in_count,
            "certified": event.certified_count,
            "attendance_rate": round(rate, 1),
            "total_collected_fee": event.total_collected_fee,
            "total_expected_fee": event.total_expected_fee,
        }

    def list_registrations(self, event_id: str, search: str = "", status: str = "all") -> List[dict]:
        event = self.get_event(event_id)
        q = search.strip().lower()
        results: List[dict] = []
        for reg in event.registrations.values():
            if status == "checked_in" and not reg.is_checked_in:
                continue
            if status == "paid_not_checked" and not (reg.is_paid and not reg.is_checked_in):
                continue
            if status == "unpaid" and reg.is_paid:
                continue
            if status == "certified" and not reg.hours_certified:
                continue

            if q:
                haystack = f"{reg.student_id} {reg.student_name} {reg.email} {reg.token} {reg.payment_last5}".lower()
                if q not in haystack:
                    continue
            results.append(reg.to_dict())
        results.sort(key=lambda item: (not item["is_checked_in"], item["registered_at"]))
        return results

    def export_attendance_csv(self, event_id: str) -> str:
        """產出含 UTF-8 BOM 的 CSV 字串，確保 Windows Excel 開啟繁體中文不亂碼"""
        event = self.get_event(event_id)
        buf = StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "活動編號",
                "活動名稱",
                "學號",
                "姓名",
                "Email",
                "社員身分",
                "早鳥優惠",
                "應繳金額(NT$)",
                "匯款末五碼",
                "繳費狀態",
                "繳費核銷時間",
                "簽到狀態",
                "簽到時間",
                "時數認證",
                "認證時數(小時)",
                "核發時間",
                "專屬憑證Token",
            ]
        )
        for reg in event.registrations.values():
            writer.writerow(
                [
                    event.event_id,
                    event.title,
                    reg.student_id,
                    reg.student_name,
                    reg.email,
                    "社員" if reg.is_member else "非社員",
                    "是" if reg.is_early_bird else "否",
                    reg.fee,
                    reg.payment_last5 or "-",
                    "已繳費" if reg.is_paid else "未繳費",
                    reg.paid_at or "-",
                    "已簽到" if reg.is_checked_in else "未簽到",
                    reg.checked_in_at or "-",
                    "已認證" if reg.hours_certified else "未認證",
                    event.credit_hours if reg.hours_certified else 0,
                    reg.certified_at or "-",
                    reg.token,
                ]
            )
        return "\ufeff" + buf.getvalue()
