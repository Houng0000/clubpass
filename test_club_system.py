"""
校園社團活動報名與 QR Code 簽到系統 — Pytest 自動化單元測試與整合測試
執行指令：pytest -v
"""
from pathlib import Path
import pytest
from club_system import (
    CapacityFullError,
    ClubEventService,
    DuplicateCheckInError,
    DuplicateRegistrationError,
    InvalidTicketError,
    UnpaidCheckInError,
    calculate_ticket_fee,
)


# =====================================================================
# 一、單元測試 (Unit Tests)：針對單一函式、邊界值與欄位驗證獨立測試
# =====================================================================
class TestUnitTicketFeeAndBoundary:
    def test_capacity_default_and_valid_boundaries(self):
        """TC-U01: 測試活動名額上限有效邊界值 (最小 1 人、預設 50 人、最大 500 人)"""
        svc = ClubEventService()
        assert svc.create_event("E1", "讀書會", max_capacity=1).max_capacity == 1
        assert svc.create_event("E2", "迎新晚會", max_capacity=50).max_capacity == 50
        assert svc.create_event("E3", "聯合舞展", max_capacity=500).max_capacity == 500

    @pytest.mark.parametrize("invalid_cap", [0, -10, 501])
    def test_capacity_out_of_range_blocked(self, invalid_cap):
        """TC-U02: 測試超出名額邊界值 (0 人、負數、501 人) 應立即擋下"""
        svc = ClubEventService()
        with pytest.raises(ValueError):
            svc.create_event("E_BAD", "異常活動", max_capacity=invalid_cap)

    def test_fee_regular_non_member(self):
        """TC-U03: 一般非社員且非早鳥，維持原價 200 元"""
        assert calculate_ticket_fee(200, is_member=False, is_early_bird=False) == 200

    def test_fee_member_discount_80_percent(self):
        """TC-U04: 社員享 8 折優惠 (200 * 0.8 = 160 元)"""
        assert calculate_ticket_fee(200, is_member=True, is_early_bird=False) == 160

    def test_fee_early_bird_minus_50(self):
        """TC-U05: 非社員早鳥折抵 50 元 (200 - 50 = 150 元)"""
        assert calculate_ticket_fee(200, is_member=False, is_early_bird=True) == 150

    def test_fee_member_plus_early_bird_stacked(self):
        """TC-U06: 社員 8 折疊加早鳥折 50 元 (200 * 0.8 - 50 = 110 元)"""
        assert calculate_ticket_fee(200, is_member=True, is_early_bird=True) == 110

    def test_fee_floor_at_zero_never_negative(self):
        """TC-U07: 低價或免費活動折抵後保底 0 元，絕不出現負數金額"""
        assert calculate_ticket_fee(30, is_member=True, is_early_bird=True) == 0
        assert calculate_ticket_fee(0, is_member=False, is_early_bird=True) == 0

    def test_invalid_student_id_or_email_blocked(self):
        """TC-U08: 學號太短或 Email 格式錯誤時應阻擋報名"""
        svc = ClubEventService()
        svc.create_event("E10", "吉他社成發", max_capacity=10)
        with pytest.raises(ValueError):
            svc.register_student("E10", "12", "王小明", "ming@pu.edu.tw")
        with pytest.raises(ValueError):
            svc.register_student("E10", "S1120001", "王小明", "wrong-email-format")

    def test_duplicate_student_registration_blocked(self):
        """TC-U09: 同一學號重複報名同一場活動應阻擋"""
        svc = ClubEventService()
        svc.create_event("E11", "攝影社外拍", max_capacity=10)
        svc.register_student("E11", "S1120055", "陳冠宇", "yu@pu.edu.tw")
        with pytest.raises(DuplicateRegistrationError):
            svc.register_student("E11", "s1120055", "陳冠宇", "yu@pu.edu.tw")

    def test_exact_capacity_limit_blocks_overflow(self):
        """TC-U10: 名額上限邊界實測（上限 2 人：第 2 人成功，第 3 人自動阻擋超收）"""
        svc = ClubEventService()
        svc.create_event("E12", "桌遊社體驗", max_capacity=2, base_fee=0)
        svc.register_student("E12", "S1120101", "同學甲", "a@pu.edu.tw")
        svc.register_student("E12", "S1120102", "同學乙", "b@pu.edu.tw")
        with pytest.raises(CapacityFullError):
            svc.register_student("E12", "S1120103", "同學丙", "c@pu.edu.tw")


# =====================================================================
# 二、整合測試 (Integration Tests)：串聯「報名 ➔ 繳費 ➔ 產 QR Code ➔ 掃碼簽到」
# =====================================================================
class TestIntegrationRegistrationToCheckIn:
    def test_end_to_end_register_pay_qrcode_and_checkin(self, tmp_path: Path):
        """TC-I01: 完整正向流程（建立活動 ➔ 社員早鳥報名 ➔ 繳費核銷 ➔ 產出 QR 圖檔 ➔ 掃碼簽到 ➔ 出席率統計）"""
        svc = ClubEventService()
        svc.create_event("DANCE2026", "熱舞社期末成果展", max_capacity=50, base_fee=200)

        reg = svc.register_student(
            "DANCE2026", "S1120308", "陳冠宇", "guanyu@pu.edu.tw", is_member=True, is_early_bird=True
        )
        assert reg.fee == 110
        assert reg.is_paid is False

        svc.confirm_payment(reg.token)
        qr_file = svc.generate_qrcode_image(reg.token, tmp_path / "ticket_S1120308.png")
        assert qr_file.exists() and qr_file.stat().st_size > 100

        checked = svc.check_in(reg.token)
        assert checked.is_checked_in is True
        summary = svc.get_attendance_summary("DANCE2026")
        assert summary["registered"] == 1
        assert summary["checked_in"] == 1
        assert summary["attendance_rate"] == 100.0

    def test_unpaid_ticket_blocked_until_payment_confirmed(self):
        """TC-I02: 未繳費攔截整合流程（報名未繳費 ➔ 現場掃碼被擋下 ➔ 補繳核銷 ➔ 重新掃碼放行）"""
        svc = ClubEventService()
        svc.create_event("CAMP2026", "資院迎新宿營", max_capacity=40, base_fee=500)
        reg = svc.register_student("CAMP2026", "S1120412", "林品妍", "pinyan@pu.edu.tw", is_member=True)

        with pytest.raises(UnpaidCheckInError):
            svc.check_in(reg.token)

        svc.confirm_payment(reg.token)
        assert svc.check_in(reg.token).is_checked_in is True

    def test_duplicate_or_forged_qrcode_rejected_at_gate(self):
        """TC-I03: 現場防弊整合流程（偽造憑證攔截 ＋ 同一張 QR Code 截圖轉傳二次掃描立即阻擋）"""
        svc = ClubEventService()
        svc.create_event("TALK2026", "業師職涯講座", max_capacity=100, base_fee=0)
        reg = svc.register_student("TALK2026", "S1120599", "張雅婷", "yating@pu.edu.tw")

        with pytest.raises(InvalidTicketError):
            svc.check_in("CLUB-FAKE-TOKEN-9999")

        svc.check_in(reg.token)
        with pytest.raises(DuplicateCheckInError):
            svc.check_in(reg.token)
