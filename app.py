import streamlit as st
import streamlit.components.v1 as components
import gspread
from google.oauth2.service_account import Credentials
import pandas as pd
import random
import time
from datetime import datetime, timezone, timedelta

# ================= 基本頁面設定 =================
st.set_page_config(
    page_title="大一英文線上單字測驗",
    page_icon="📝",
    layout="centered",
    initial_sidebar_state="collapsed"
)

st.markdown("""
    <style>
    #MainMenu {visibility: hidden;}
    footer {visibility: hidden;}
    header {visibility: hidden;}
    .stTextInput input {
        font-size: 18px !important;
        padding: 10px !important;
        -webkit-user-select: text !important;
        user-select: text !important;
    }
    /* 禁止長按選取題目文字與跳出手機系統選單（保留輸入框可正常打字） */
    .no-copy-zone, .no-copy-zone * {
        -webkit-touch-callout: none !important;
        -webkit-user-select: none !important;
        -khtml-user-select: none !important;
        -moz-user-select: none !important;
        -ms-user-select: none !important;
        user-select: none !important;
    }
    </style>
""", unsafe_allow_html=True)

# ================= 連接 Google Sheet =================
@st.cache_resource
def get_gsheet_client():
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive"
    ]
    creds_dict = dict(st.secrets["gcp_service_account"])
    creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
    return gspread.authorize(creds)

SHEET_NAME = st.secrets.get("SHEET_NAME", "大一英文線上單字測驗資料庫")
ADMIN_PASSWORD = str(st.secrets.get("ADMIN_PASSWORD", "nuu1234"))
SYSTEM_SHEETS = {"考場設定", "成績紀錄", "學生名單", "期末總表", "總成績表", "助教操作說明"}

def format_num(val):
    """整數顯示為整數（如 85），有小數則保留小數（如 87.5）"""
    f_val = round(float(val), 2)
    return int(f_val) if f_val.is_integer() else f_val

# 快取 15 秒：全班 60 人同時登入與打字也只會共用同一份快取，徹底避免 Google Sheets API 429 超限
@st.cache_data(ttl=15, show_spinner=False)
def load_exam_data():
    client = get_gsheet_client()
    sh = client.open(SHEET_NAME)
    
    all_ws_titles = [ws.title for ws in sh.worksheets()]
    bank_sheets = [t for t in all_ws_titles if "題庫" in t]
    roster_sheets = [t for t in all_ws_titles if t.startswith("名單_") or t.startswith("名單-")]
    
    if not bank_sheets:
        bank_sheets = [
            t for t in all_ws_titles
            if t not in SYSTEM_SHEETS and t not in roster_sheets
        ]
    
    ws_cfg = sh.worksheet("考場設定")
    cfg_records = ws_cfg.get_all_records()
    cfg = {str(row["參數"]).strip(): str(row["設定值"]).strip() for row in cfg_records if row.get("參數")}
    
    class_list = []
    class_to_sheet = {}
    for rs in roster_sheets:
        c_name = rs.replace("名單_", "", 1).replace("名單-", "", 1).strip()
        if c_name:
            class_list.append(c_name)
            class_to_sheet[c_name] = rs

    current_class = cfg.get("班級名稱", class_list[0] if class_list else "未指定班級")
    current_class_roster = {}
    if current_class in class_to_sheet:
        ws_roster = sh.worksheet(class_to_sheet[current_class])
        raw_roster = ws_roster.get_all_records()
        for r in raw_roster:
            s_id = str(r.get("學號", "")).strip().upper()
            s_name = str(r.get("姓名", "")).strip()
            if s_id and s_name:
                current_class_roster[s_id] = s_name

    default_bank = bank_sheets[0] if bank_sheets else "題庫_Unit 1"
    target_sheet = cfg.get("目前題庫分頁", default_bank)
    if target_sheet not in all_ws_titles and bank_sheets:
        target_sheet = bank_sheets[0]
        
    ws_q = sh.worksheet(target_sheet)
    q_records = ws_q.get_all_records()
    
    questions = []
    for r in q_records:
        sentence = str(r.get("句子", "")).strip()
        if not sentence:
            continue
        raw_parts = str(r.get("正解", "")).split(";")
        blank_groups = [
            [ans.strip().lower() for ans in part.split("|") if ans.strip()]
            for part in raw_parts if part.strip()
        ]
        questions.append({
            "id": str(r.get("題號", "")).strip(),
            "sentence": sentence,
            "blanks": blank_groups
        })
    return cfg, questions, bank_sheets, target_sheet, current_class_roster, class_list

def update_exam_settings_batch(updates_dict):
    client = get_gsheet_client()
    sh = client.open(SHEET_NAME)
    ws_cfg = sh.worksheet("考場設定")
    
    for param_name, new_value in updates_dict.items():
        cell = ws_cfg.find(param_name)
        if cell:
            ws_cfg.update_cell(cell.row, cell.col + 1, str(new_value))
        else:
            ws_cfg.append_row([param_name, str(new_value), "由老師後台自動建立"], value_input_option="USER_ENTERED")
    # 老師更新設定後立即清除快取，讓最新設定馬上生效
    load_exam_data.clear()

def lock_student_seat(class_name, exam_title, student_id, student_name):
    """入場即鎖定學號：遇到短暫 API 流量尖峰會自動重試，確保學生順利入場"""
    for attempt in range(3):
        try:
            client = get_gsheet_client()
            sh = client.open(SHEET_NAME)
            ws_res = sh.worksheet("成績紀錄")
            existing = ws_res.get_all_records()
            
            for r in existing:
                r_id = str(r.get("學號", "")).strip().upper()
                r_exam = str(r.get("測驗名稱", "")).strip()
                r_class = str(r.get("班級", class_name)).strip()
                if r_id == student_id and r_exam == exam_title and r_class == class_name:
                    status_txt = str(r.get("作答狀態", "")).strip()
                    if "作答中" in status_txt:
                        return False, "❌ 此學號目前正在另一台裝置作答中！同一時段不可重複登入使用。"
                    else:
                        return False, "❌ 系統紀錄顯示此學號已完成本次測驗，不可重複作答！"

            tw_tz = timezone(timedelta(hours=8))
            now_str = datetime.now(tw_tz).strftime("%Y-%m-%d %H:%M:%S")
            lock_row = [
                now_str,
                class_name,
                exam_title,
                student_id,
                student_name,
                0,
                "⏳ 作答中（已鎖定學號）",
                "尚未交卷"
            ]
            ws_res.append_row(lock_row, value_input_option="USER_ENTERED")
            return True, "OK"
        except Exception as e:
            if "429" in str(e) and attempt < 2:
                time.sleep(1.5 + random.uniform(0.2, 1.0))
                continue
            raise e

def save_or_update_result_to_sheet(row_data):
    """交卷寫入：遇 429 流量尖峰自動重試 3 次，保證成績不遺失"""
    for attempt in range(3):
        try:
            client = get_gsheet_client()
            sh = client.open(SHEET_NAME)
            ws_res = sh.worksheet("成績紀錄")
            all_values = ws_res.get_all_values()
            
            target_class = str(row_data[1]).strip()
            target_exam = str(row_data[2]).strip()
            target_id = str(row_data[3]).strip().upper()

            for idx in range(len(all_values) - 1, 0, -1):
                row = all_values[idx]
                if len(row) >= 7:
                    if (str(row[1]).strip() == target_class and
                        str(row[2]).strip() == target_exam and
                        str(row[3]).strip().upper() == target_id and
                        "作答中" in str(row[6])):
                        row_num = idx + 1
                        ws_res.update(f"A{row_num}:H{row_num}", [row_data], value_input_option="USER_ENTERED")
                        return

            ws_res.append_row(row_data, value_input_option="USER_ENTERED")
            return
        except Exception as e:
            if "429" in str(e) and attempt < 2:
                time.sleep(1.5 + random.uniform(0.2, 1.0))
                continue
            raise e

@st.cache_data(ttl=5, show_spinner=False)
def load_results_df():
    client = get_gsheet_client()
    sh = client.open(SHEET_NAME)
    ws_res = sh.worksheet("成績紀錄")
    records = ws_res.get_all_records()
    return pd.DataFrame(records) if records else pd.DataFrame()

# ================= 狀態初始化 =================
if "stage" not in st.session_state:
    st.session_state.stage = "login"
if "admin_auth" not in st.session_state:
    st.session_state.admin_auth = False
if "student_id" not in st.session_state:
    st.session_state.student_id = ""
if "student_name" not in st.session_state:
    st.session_state.student_name = ""
if "shuffled_questions" not in st.session_state:
    st.session_state.shuffled_questions = []
if "start_timestamp" not in st.session_state:
    st.session_state.start_timestamp = None
if "submit_reason" not in st.session_state:
    st.session_state.submit_reason = "正常交卷"
if "final_score" not in st.session_state:
    st.session_state.final_score = 0
if "student_wrong_ids" not in st.session_state:
    st.session_state.student_wrong_ids = ""
if "locked_exam_meta" not in st.session_state:
    st.session_state.locked_exam_meta = None

is_admin_mode = st.query_params.get("admin") == "1" or st.session_state.admin_auth

# 學生一旦進入作答或已交卷階段，直接從個人 session 讀取考場參數，完全零 API 讀取！
if not is_admin_mode and st.session_state.stage in ("exam", "submitted") and st.session_state.locked_exam_meta:
    meta = st.session_state.locked_exam_meta
    exam_status = "開放中"
    class_name = meta["class_name"]
    exam_title = meta["exam_title"]
    time_limit_sec = meta["time_limit_sec"]
    grace_sec = meta["grace_sec"]
    points_per_q = meta["points_per_q"]
    full_score = meta["full_score"]
    all_questions = st.session_state.shuffled_questions
    bank_sheets, current_bank, current_class_roster, class_list = [], "", {}, []
else:
    try:
        cfg, all_questions, bank_sheets, current_bank, current_class_roster, class_list = load_exam_data()
    except Exception as e:
        st.warning("⏳ 目前連線人數較多，系統正在自動重試讀取考場資料，請稍候 2 秒...")
        time.sleep(2)
        try:
            cfg, all_questions, bank_sheets, current_bank, current_class_roster, class_list = load_exam_data()
        except Exception as e2:
            st.error(f"⚠️ 無法讀取測驗資料庫，請稍後重新整理頁面。錯誤訊息：{e2}")
            st.stop()

    exam_status = cfg.get("測驗狀態", "已關閉")
    class_name = cfg.get("班級名稱", class_list[0] if class_list else "未指定班級")
    exam_title = cfg.get("測驗名稱", "線上單字測驗")
    time_limit_sec = int(float(cfg.get("作答總秒數", 300)))
    grace_sec = float(cfg.get("允許切屏寬限秒數", 1.5))
    points_per_q = float(cfg.get("每題配分", 5))
    full_score = format_num(len(all_questions) * points_per_q)

# =====================================================================
# 🖥️ 老師即時監測後台模式（網址加上 ?admin=1 或點選下方入口進入）
# =====================================================================
if is_admin_mode:
    st.title("🖥️ 老師考場即時監測看板")

    if not st.session_state.admin_auth:
        pwd = st.text_input("請輸入老師後台密碼", type="password")
        col_login, col_back = st.columns(2)
        with col_login:
            if st.button("🔓 登入監測系統", type="primary", use_container_width=True):
                if pwd == ADMIN_PASSWORD:
                    st.session_state.admin_auth = True
                    st.rerun()
                else:
                    st.error("❌ 密碼錯誤！")
        with col_back:
            if st.button("⬅️ 返回考生畫面", use_container_width=True):
                st.query_params.clear()
                st.rerun()
        st.stop()

    top_c1, top_c2, top_c3 = st.columns([2, 2, 1])
    with top_c1:
        st.markdown(f"**目前測驗：** `{exam_title}`")
        roster_badge = f"（已連動 `名單_{class_name}` 共 {len(current_class_roster)} 人）" if current_class_roster else "（無名單限制）"
        st.markdown(f"**班級 / 題庫：** `{class_name}` {roster_badge} ｜ `{current_bank}`")
        st.markdown(f"**配分規則：** `{len(all_questions)} 題 × {format_num(points_per_q)} 分 = 滿分 {full_score} 分`")
    with top_c2:
        if exam_status == "開放中":
            st.success("🟢 考場狀態：**開放中**")
            if st.button("🔒 立即關閉測驗", use_container_width=True):
                update_exam_settings_batch({"測驗狀態": "已關閉"})
                st.rerun()
        else:
            st.warning("🔴 考場狀態：**已關閉**")
            if st.button("🟢 立即開放測驗", type="primary", use_container_width=True):
                update_exam_settings_batch({"測驗狀態": "開放中"})
                st.rerun()
    with top_c3:
        if st.button("🔄 刷新", use_container_width=True):
            load_results_df.clear()
            st.rerun()
        if st.button("🚪 登出", use_container_width=True):
            st.session_state.admin_auth = False
            st.query_params.clear()
            st.rerun()

    with st.expander("⚙️ 考場班級、單元、配分與測驗設定切換器", expanded=False):
        with st.form("exam_switcher_form"):
            sw_c1, sw_c2 = st.columns(2)
            with sw_c1:
                curr_idx = bank_sheets.index(current_bank) if current_bank in bank_sheets else 0
                selected_bank = st.selectbox(
                    "📚 選擇出題題庫分頁（自動抓取試算表所有題庫）",
                    options=bank_sheets,
                    index=curr_idx
                )
                if class_list:
                    class_options = list(class_list)
                    if class_name and class_name not in class_options:
                        class_options.insert(0, class_name)
                    c_idx = class_options.index(class_name) if class_name in class_options else 0
                    new_class_name = st.selectbox(
                        "🏫 選擇考試班級（自動讀取對應「名單_班級」分頁）",
                        options=class_options,
                        index=c_idx
                    )
                else:
                    new_class_name = st.text_input("🏫 班級名稱（建立「名單_班級名稱」分頁可啟用下拉選單）", value=class_name)

                new_points_per_q = st.number_input(
                    "🎯 每題配分（單題分數，支援小數如 2.5）",
                    min_value=0.5,
                    max_value=100.0,
                    value=float(points_per_q),
                    step=0.5
                )
            with sw_c2:
                new_exam_title = st.text_input("📝 測驗名稱（對應成績紀錄欄位）", value=exam_title)
                new_time_limit = st.number_input(
                    "⏱️ 作答總秒數（例如 300 = 5 分鐘）",
                    min_value=30,
                    max_value=3600,
                    value=time_limit_sec,
                    step=30
                )
                st.info(f"💡 目前題庫共 **{len(all_questions)} 題**；滿分為 **{format_num(len(all_questions) * new_points_per_q)} 分**。")

            save_cfg_btn = st.form_submit_button("💾 儲存設定並立即套用", type="primary", use_container_width=True)
            if save_cfg_btn:
                update_exam_settings_batch({
                    "目前題庫分頁": selected_bank,
                    "測驗名稱": new_exam_title.strip(),
                    "班級名稱": new_class_name.strip(),
                    "作答總秒數": int(new_time_limit),
                    "每題配分": format_num(new_points_per_q)
                })
                st.success("✅ 已成功更新考場設定、班級與配分！")
                st.rerun()

    st.divider()

    with st.expander("📱 展開教室大螢幕投影 QR Code（讓學生手機掃描入場）", expanded=(exam_status == "開放中")):
        qr_col1, qr_col2 = st.columns([1, 2])
        with qr_col1:
            qr_html = """
            <div id="qr-container" style="text-align:center;"></div>
            <script>
                const cleanUrl = window.parent.location.origin + window.parent.location.pathname;
                const qrApi = "https://api.qrserver.com/v1/create-qr-code/?size=200x200&data=" + encodeURIComponent(cleanUrl);
                document.getElementById("qr-container").innerHTML =
                    `<img src="${qrApi}" style="border:6px solid #fff; border-radius:8px; box-shadow:0 2px 8px rgba(0,0,0,0.15);" />`;
            </script>
            """
            components.html(qr_html, height=220)
        with qr_col2:
            st.markdown(f"### 📝 {exam_title}")
            st.markdown(
                f"- **班級：** {class_name}\n"
                f"- **題數與配分：** 共 {len(all_questions)} 題，每題 {format_num(points_per_q)} 分（滿分 {full_score} 分）\n"
                f"- **作答限時：** {time_limit_sec // 60} 分 {time_limit_sec % 60} 秒\n"
                f"- **防作弊規定：** 離開考試畫面或退出全螢幕超過 **{grace_sec} 秒** 系統將直接強制交卷鎖定！"
            )

    st.divider()

    df_res = load_results_df()
    if not df_res.empty and "測驗名稱" in df_res.columns:
        df_curr = df_res[
            (df_res["測驗名稱"].astype(str).str.strip() == exam_title) &
            (df_res["班級"].astype(str).str.strip() == class_name)
        ].copy() if "班級" in df_res.columns else df_res[df_res["測驗名稱"].astype(str).str.strip() == exam_title].copy()
    else:
        df_curr = pd.DataFrame()

    total_entry = len(df_curr)
    in_progress_count = len(df_curr[df_curr["作答狀態"].astype(str).str.contains("作答中")]) if total_entry > 0 else 0
    submitted_df = df_curr[~df_curr["作答狀態"].astype(str).str.contains("作答中")] if total_entry > 0 else pd.DataFrame()
    total_sub = len(submitted_df)
    cheated_df = submitted_df[submitted_df["作答狀態"].astype(str).str.contains("違規")] if total_sub > 0 else pd.DataFrame()
    cheated_count = len(cheated_df)
    avg_score = round(pd.to_numeric(submitted_df["總分"], errors="coerce").mean(), 1) if total_sub > 0 else 0

    m1, m2, m3, m4 = st.columns(4)
    roster_total_str = f" / {len(current_class_roster)} 人" if current_class_roster else " 人"
    m1.metric("已交卷人數", f"{total_sub}{roster_total_str}")
    m2.metric("目前作答中", f"{in_progress_count} 人")
    m3.metric("⚠️ 切屏違規", f"{cheated_count} 人")
    m4.metric("已交卷平均分", f"{avg_score} 分")

    if cheated_count > 0:
        st.error(f"🚨 **即時違規警示：** 偵測到 **{cheated_count}** 位學生於作答中切換畫面並已強制鎖卷！")
        st.dataframe(
            cheated_df[["交卷時間", "學號", "姓名", "總分", "作答狀態"]],
            use_container_width=True,
            hide_index=True
        )

    st.subheader("📋 考場即時動態與交卷名單（最新狀態排在最上方）")
    if total_entry > 0:
        st.dataframe(
            df_curr.iloc[::-1][["交卷時間", "學號", "姓名", "總分", "作答狀態", "錯題明細"]],
            use_container_width=True,
            hide_index=True
        )
    else:
        st.info("目前尚無學生入場或交卷，點擊上方「🔄 刷新」即可即時查看。")

    st.stop()

# =====================================================================
# 📱 學生端：閱卷與寫入函式
# =====================================================================
def grade_and_submit(reason="正常交卷"):
    if st.session_state.stage == "submitted":
        return
    
    questions = st.session_state.shuffled_questions
    correct_count = 0
    teacher_wrong_list = []
    student_wrong_nums = []

    for idx, q in enumerate(questions, 1):
        blanks = q["blanks"]
        all_blanks_correct = True
        user_inputs_disp = []
        expected_disp = []

        for b_idx, valid_ans_list in enumerate(blanks):
            u_ans = st.session_state.get(f"ans_{q['id']}_{b_idx}", "").strip().lower()
            user_inputs_disp.append(u_ans if u_ans else "(未填)")
            expected_disp.append("/".join(valid_ans_list))
            if u_ans not in valid_ans_list:
                all_blanks_correct = False

        if all_blanks_correct:
            correct_count += 1
        else:
            teacher_wrong_list.append(
                f"Q{q['id']}:{' ; '.join(user_inputs_disp)}→{' ; '.join(expected_disp)}"
            )
            student_wrong_nums.append(f"第 {idx} 題")

    score = format_num(correct_count * points_per_q)
    teacher_wrong_str = " | ".join(teacher_wrong_list) if teacher_wrong_list else "全對"
    student_wrong_str = "、".join(student_wrong_nums) if student_wrong_nums else "無（全對）"
    
    tw_tz = timezone(timedelta(hours=8))
    now_str = datetime.now(tw_tz).strftime("%Y-%m-%d %H:%M:%S")

    row_to_save = [
        now_str,
        class_name,
        exam_title,
        st.session_state.student_id,
        st.session_state.student_name,
        score,
        reason,
        teacher_wrong_str
    ]

    try:
        save_or_update_result_to_sheet(row_to_save)
    except Exception as e:
        st.error(f"成績寫入失敗，請立刻舉手向老師反映並保留此畫面截圖：{e}")

    st.session_state.final_score = score
    st.session_state.student_wrong_ids = student_wrong_str
    st.session_state.submit_reason = reason
    st.session_state.stage = "submitted"

# ================= 階段 1：登入與規則確認 =================
if st.session_state.stage == "login":
    st.title(f"📝 {exam_title}")
    st.caption(f"班級：{class_name} ｜ 共 {len(all_questions)} 題（每題 {format_num(points_per_q)} 分，滿分 {full_score} 分）｜ 限時：{time_limit_sec // 60} 分 {time_limit_sec % 60} 秒")

    if exam_status != "開放中":
        st.warning("🔒 目前測驗尚未開放（或已結束），請聽從老師指示再重新整理頁面。")
        if st.button("🔄 重新整理狀態"):
            load_exam_data.clear()
            st.rerun()
        st.divider()
        if st.button("🔧 老師監測入口"):
            st.query_params["admin"] = "1"
            st.rerun()
        st.stop()

    st.error(
        "🚨 **考場提醒（請務必留意）：**\n"
        "1. 作答時**請勿點擊任何彈出通知**；建議先從手機螢幕上方往下滑，開啟有 **「月亮圖示」的勿擾模式**（⚠️ 切勿開啟飛機圖示的飛航模式，以免斷網無法交卷）。\n"
        "2. 點擊下方開始按鈕後將**直接進入全螢幕作答**，**嚴禁退出全螢幕、切換其他 App、切換分頁或使用分割畫面**。\n"
        f"3. 系統偵測離開考試畫面或退出全螢幕超過 **{grace_sec} 秒**，將直接判定違規並**強制自動交卷鎖定**！"
    )

    s_id = st.text_input(
        "學號（請輸入完整學號，輸入後系統將自動核對姓名）",
        placeholder="例如：U11301001"
    )
    clean_id = s_id.strip().upper()
    matched_name = ""
    can_start = False

    if current_class_roster:
        if clean_id:
            if clean_id in current_class_roster:
                matched_name = current_class_roster[clean_id]
                st.text_input("考生姓名（系統自動帶出，請確認是否為本人）", value=matched_name, disabled=True)
                st.success(f"✅ 已核對本班名單：**{clean_id} {matched_name}**（每位學號僅限登入一次，不可重複或代考）")
                can_start = True
            else:
                st.text_input("考生姓名", value="查無此學號", disabled=True)
                st.error(f"❌ 班級「**{class_name}**」名單中查無學號 `{clean_id}`，請確認學號是否輸入錯誤或是否選錯班級！")
        else:
            st.text_input("考生姓名", value="（請先於上方輸入學號）", disabled=True)
    else:
        s_name_manual = st.text_input("中文姓名", placeholder="例如：王小明")
        matched_name = s_name_manual.strip()
        can_start = bool(clean_id and matched_name)

    start_clicked = st.button(
        "🚀 我已確認身分並了解規則，進入全螢幕開始作答",
        use_container_width=True,
        type="primary",
        disabled=not can_start
    )

    if can_start:
        components.html("""
        <script>
        (function() {
            const parentDoc = window.parent.document;
            function attachFullscreenHook() {
                const buttons = parentDoc.querySelectorAll('button');
                buttons.forEach(btn => {
                    const txt = (btn.textContent || btn.innerText || '').trim();
                    if (txt.includes('進入全螢幕開始作答') && !btn.__fsHooked) {
                        btn.__fsHooked = true;
                        btn.addEventListener('click', function() {
                            const el = parentDoc.documentElement;
                            if (el.requestFullscreen) {
                                el.requestFullscreen().catch(() => {});
                            } else if (el.webkitRequestFullscreen) {
                                el.webkitRequestFullscreen();
                            }
                        }, true);
                    }
                });
            }
            attachFullscreenHook();
            setTimeout(attachFullscreenHook, 300);
            setTimeout(attachFullscreenHook, 800);
        })();
        </script>
        """, height=0)

    if start_clicked and can_start:
        with st.spinner("正在核對入場資格並鎖定考卷..."):
            try:
                locked_ok, lock_msg = lock_student_seat(class_name, exam_title, clean_id, matched_name)
            except Exception as e:
                locked_ok, lock_msg = False, f"⚠️ 連線人數較多，請再按一次「進入全螢幕開始作答」。（{e}）"
        if not locked_ok:
            components.html("""
            <script>
                if (window.parent.document.fullscreenElement && window.parent.document.exitFullscreen) {
                    window.parent.document.exitFullscreen().catch(() => {});
                }
            </script>
            """, height=0)
            st.error(lock_msg)
        else:
            qs = list(all_questions)
            random.shuffle(qs)
            st.session_state.student_id = clean_id
            st.session_state.student_name = matched_name
            st.session_state.shuffled_questions = qs
            st.session_state.start_timestamp = time.time()
            # 將考場設定鎖定在學生個人 session 中，作答全程不再讀取 Google Sheet
            st.session_state.locked_exam_meta = {
                "class_name": class_name,
                "exam_title": exam_title,
                "time_limit_sec": time_limit_sec,
                "grace_sec": grace_sec,
                "points_per_q": points_per_q,
                "full_score": full_score
            }
            st.session_state.stage = "exam"
            st.rerun()

    st.divider()
    if st.button("🔧 老師監測入口"):
        st.query_params["admin"] = "1"
        st.rerun()

# ================= 階段 2：全螢幕作答 ＋ 防切屏 ＋ 防翻譯 ＋ 防長按複製 =================
elif st.session_state.stage == "exam":
    elapsed = time.time() - st.session_state.start_timestamp
    remaining = max(0, int(time_limit_sec - elapsed))
    if remaining <= 0:
        grade_and_submit(reason="⏰ 時間到自動交卷")
        st.rerun()

    st.subheader(f"✍️ {exam_title}")
    st.info(f"考生：**{st.session_state.student_id} {st.session_state.student_name}** ｜ 每題 **{format_num(points_per_q)} 分**（滿分 {full_score} 分）")

    if st.button("VIOLATION_AUTO_SUBMIT", key="hidden_violation_btn"):
        grade_and_submit(reason="⚠️ 切屏或退出全螢幕違規強制交卷")
        st.rerun()

    grace_ms = int(grace_sec * 1000)
    anti_cheat_js = f"""
    <div id="timer-box" style="background:#fff3cd; border:1px solid #ffeeba; padding:10px; border-radius:8px; text-align:center; font-family:sans-serif; font-weight:bold; color:#856404; font-size:16px;">
        ⏳ 剩餘作答時間：<span id="countdown">{remaining}</span> 秒
        <button id="fs-btn" onclick="ensureFullScreen()" style="display:none; margin-left:10px; padding:4px 10px; font-size:13px; border-radius:5px; border:1px solid #856404; background:#fff; color:#856404; cursor:pointer;">
            ⛶ 恢復全螢幕
        </button>
    </div>
    <script>
    const parentDoc = window.parent.document;
    const parentWin = window.parent;
    const GRACE_MS = {grace_ms};
    const EXAM_LOADED_AT = Date.now();
    const WARMUP_MS = 4000;

    // 將 VIOLATION_AUTO_SUBMIT 按鈕移出畫面可視區（維持可被 JS 點擊）
    parentDoc.querySelectorAll('button').forEach(b => {{
        const txt = (b.textContent || b.innerText || '').trim();
        if (txt.includes('VIOLATION_AUTO_SUBMIT')) {{
            const wrap = b.closest('div[data-testid="stButton"]') || b;
            wrap.style.position = 'fixed';
            wrap.style.left = '-9999px';
            wrap.style.opacity = '0';
        }}
    }});

    // 1. 禁止瀏覽器內建翻譯
    parentDoc.documentElement.setAttribute('translate', 'no');
    parentDoc.documentElement.classList.add('notranslate');
    if (!parentDoc.querySelector('meta[name="google"]')) {{
        const meta = parentDoc.createElement('meta');
        meta.name = 'google';
        meta.content = 'notranslate';
        parentDoc.head.appendChild(meta);
    }}

    // 2. 全面鎖死長按彈出選單、選取文字與複製（輸入框 input 除外）
    if (!parentWin.__antiCopyInstalled) {{
        parentWin.__antiCopyInstalled = true;
        parentDoc.addEventListener('contextmenu', function(e) {{
            if (e.target.tagName !== 'INPUT') e.preventDefault();
        }}, {{ passive: false }});
        parentDoc.addEventListener('selectstart', function(e) {{
            if (e.target.tagName !== 'INPUT') e.preventDefault();
        }}, {{ passive: false }});
        parentDoc.addEventListener('copy', function(e) {{
            if (e.target.tagName !== 'INPUT') e.preventDefault();
        }}, {{ passive: false }});
        parentDoc.addEventListener('cut', function(e) {{
            if (e.target.tagName !== 'INPUT') e.preventDefault();
        }}, {{ passive: false }});
    }}

    // 3. 檢查目前是否已在全螢幕；若支援全螢幕但尚未進入，才顯示「⛶ 恢復全螢幕」備用小鈕
    let wasFullscreen = Boolean(parentDoc.fullscreenElement || parentDoc.webkitFullscreenElement);
    function ensureFullScreen() {{
        const el = parentDoc.documentElement;
        if (el.requestFullscreen) {{
            el.requestFullscreen().then(() => {{
                wasFullscreen = true;
                document.getElementById('fs-btn').style.display = 'none';
            }}).catch(() => {{}});
        }} else if (el.webkitRequestFullscreen) {{
            el.webkitRequestFullscreen();
            wasFullscreen = true;
            document.getElementById('fs-btn').style.display = 'none';
        }}
    }}
    const supportsFs = Boolean(parentDoc.documentElement.requestFullscreen || parentDoc.documentElement.webkitRequestFullscreen);
    if (supportsFs && !wasFullscreen) {{
        document.getElementById('fs-btn').style.display = 'inline-block';
    }}

    // 4. 關閉手機鍵盤自動拼字檢查與記憶建議
    function disableAutocomplete() {{
        const inputs = parentDoc.querySelectorAll('input[type="text"]');
        inputs.forEach(inp => {{
            inp.setAttribute('autocomplete', 'off');
            inp.setAttribute('autocorrect', 'off');
            inp.setAttribute('autocapitalize', 'none');
            inp.setAttribute('spellcheck', 'false');
            inp.setAttribute('translate', 'no');
        }});
    }}
    disableAutocomplete();
    setInterval(disableAutocomplete, 1000);

    // 5. 絕對時間差偵測（切屏、切換 App 或退出全螢幕超過寬限秒數即鎖卷）
    let leftAt = null;
    let violated = false;

    function isWarmingUp() {{
        return (Date.now() - EXAM_LOADED_AT) < WARMUP_MS;
    }}

    function fireViolationSubmit() {{
        if (violated) return;
        violated = true;
        const banner = document.getElementById('timer-box');
        if (banner) {{
            banner.style.background = '#dc3545';
            banner.style.color = '#ffffff';
            banner.innerText = '🚨 偵測到離開測驗畫面或退出全螢幕違規！正在強制自動交卷...';
        }}
        const buttons = parentDoc.querySelectorAll('button');
        let clicked = false;
        buttons.forEach(b => {{
            const txt = (b.textContent || b.innerText || '').trim();
            if (txt.includes('VIOLATION_AUTO_SUBMIT')) {{
                b.click();
                clicked = true;
            }}
        }});
        if (!clicked) {{
            buttons.forEach(b => {{
                const txt = (b.textContent || b.innerText || '').trim();
                if (txt.includes('確認交卷')) b.click();
            }});
        }}
    }}

    function markLeft(force) {{
        if (!force && isWarmingUp()) return;
        if (!leftAt) {{
            leftAt = Date.now();
        }}
    }}

    function checkReturn() {{
        if (leftAt) {{
            const awayDuration = Date.now() - leftAt;
            if (awayDuration >= GRACE_MS) {{
                fireViolationSubmit();
            }} else {{
                leftAt = null;
            }}
        }}
    }}

    setInterval(function() {{
        if (parentDoc.hidden) {{
            markLeft(true);
        }} else if (!parentDoc.hasFocus() && !isWarmingUp()) {{
            markLeft(false);
        }} else if (parentDoc.hasFocus() && leftAt) {{
            checkReturn();
        }}

        if (leftAt && (Date.now() - leftAt >= GRACE_MS)) {{
            fireViolationSubmit();
        }}
    }}, 300);

    parentDoc.addEventListener('visibilitychange', function() {{
        if (parentDoc.hidden) {{
            markLeft(true);
        }} else {{
            checkReturn();
        }}
    }});

    parentWin.addEventListener('blur', function() {{ markLeft(false); }});
    parentWin.addEventListener('pagehide', function() {{ markLeft(true); }});
    parentWin.addEventListener('focus', checkReturn);
    parentWin.addEventListener('pageshow', checkReturn);

    parentDoc.addEventListener('fullscreenchange', function() {{
        if (parentDoc.fullscreenElement) {{
            wasFullscreen = true;
            document.getElementById('fs-btn').style.display = 'none';
            checkReturn();
        }} else if (wasFullscreen && !isWarmingUp()) {{
            markLeft(true);
        }}
    }});

    // 6. 倒數計時器
    const endTime = Date.now() + ({remaining} * 1000);
    const cdEl = document.getElementById('countdown');
    const timerInterval = setInterval(function() {{
        const secsLeft = Math.max(0, Math.ceil((endTime - Date.now()) / 1000));
        if (secsLeft <= 0) {{
            clearInterval(timerInterval);
            cdEl.innerText = "0 (正在自動交卷...)";
            const buttons = parentDoc.querySelectorAll('button');
            buttons.forEach(b => {{
                const txt = (b.textContent || b.innerText || '').trim();
                if (txt.includes('確認交卷')) b.click();
            }});
        }} else {{
            cdEl.innerText = secsLeft;
            if (secsLeft <= 30) {{
                document.getElementById('timer-box').style.background = '#f8d7da';
                document.getElementById('timer-box').style.color = '#721c24';
            }}
        }}
    }}, 500);
    </script>
    """
    components.html(anti_cheat_js, height=62)

    for idx, q in enumerate(st.session_state.shuffled_questions, 1):
        st.markdown(
            f'<div translate="no" class="notranslate no-copy-zone" style="font-size:17px; line-height:1.6; margin-bottom:6px;">'
            f'<strong>{idx}. {q["sentence"]}</strong></div>',
            unsafe_allow_html=True
        )
        num_blanks = len(q["blanks"])
        if num_blanks == 1:
            st.text_input(
                label=f"第 {idx} 題答案",
                key=f"ans_{q['id']}_0",
                placeholder="請輸入完整英文單字...",
                label_visibility="collapsed"
            )
        else:
            cols = st.columns(num_blanks)
            for b_idx in range(num_blanks):
                with cols[b_idx]:
                    st.text_input(
                        label=f"第 {idx} 題第 {b_idx + 1} 格",
                        key=f"ans_{q['id']}_{b_idx}",
                        placeholder=f"第 {b_idx + 1} 格單字..."
                    )
        st.divider()

    if st.button("✅ 確認交卷（送出後無法修改）", type="primary", use_container_width=True):
        grade_and_submit(reason="正常交卷")
        st.rerun()

# ================= 階段 3：交卷鎖定與成績顯示（不揭露正解） =================
elif st.session_state.stage == "submitted":
    components.html("""
    <script>
        if (window.parent.document.fullscreenElement && window.parent.document.exitFullscreen) {
            window.parent.document.exitFullscreen().catch(() => {});
        }
    </script>
    """, height=0)

    if "違規" in st.session_state.submit_reason:
        st.error(f"🚨 **{st.session_state.submit_reason}**！系統偵測到您於作答期間離開測驗畫面，已強制鎖定並送出成績。")
    else:
        st.success(f"🎉 **{st.session_state.submit_reason}**！成績已自動登錄至老師成績表。")

    st.metric(
        label=f"考生：{st.session_state.student_id} {st.session_state.student_name}（滿分 {full_score} 分）",
        value=f"{st.session_state.final_score} 分"
    )
    st.write(f"**答錯題號（畫面題序）：** {st.session_state.student_wrong_ids}")
    st.caption("為維護考場公平，交卷後不顯示正確單字拼法。請將手機平放桌面，等待全班測驗結束。")