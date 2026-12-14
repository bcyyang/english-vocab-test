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
SYSTEM_SHEETS = {"考場設定", "成績紀錄", "期末總表", "總成績表", "助教操作說明"}

def format_num(val):
    """整數顯示為整數（如 85），有小數則保留小數（如 87.5）"""
    f_val = round(float(val), 2)
    return int(f_val) if f_val.is_integer() else f_val

def load_exam_data():
    client = get_gsheet_client()
    sh = client.open(SHEET_NAME)
    
    # 取得所有工作表名稱，自動篩選出題庫分頁
    all_ws_titles = [ws.title for ws in sh.worksheets()]
    bank_sheets = [t for t in all_ws_titles if "題庫" in t]
    if not bank_sheets:
        bank_sheets = [t for t in all_ws_titles if t not in SYSTEM_SHEETS]
    
    # 讀取考場設定
    ws_cfg = sh.worksheet("考場設定")
    cfg_records = ws_cfg.get_all_records()
    cfg = {str(row["參數"]).strip(): str(row["設定值"]).strip() for row in cfg_records if row.get("參數")}
    
    # 決定要讀取哪個題庫分頁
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
    return cfg, questions, bank_sheets, target_sheet

def update_exam_settings_batch(updates_dict):
    """批次更新考場設定；若參數列不存在則自動新增於最下方"""
    client = get_gsheet_client()
    sh = client.open(SHEET_NAME)
    ws_cfg = sh.worksheet("考場設定")
    
    for param_name, new_value in updates_dict.items():
        cell = ws_cfg.find(param_name)
        if cell:
            ws_cfg.update_cell(cell.row, cell.col + 1, str(new_value))
        else:
            ws_cfg.append_row([param_name, str(new_value), "由老師後台自動建立"], value_input_option="USER_ENTERED")

def save_result_to_sheet(row_data):
    client = get_gsheet_client()
    sh = client.open(SHEET_NAME)
    ws_res = sh.worksheet("成績紀錄")
    ws_res.append_row(row_data, value_input_option="USER_ENTERED")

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

try:
    cfg, all_questions, bank_sheets, current_bank = load_exam_data()
except Exception as e:
    st.error(f"⚠️ 無法讀取測驗資料庫，請確認「考場設定」與題庫分頁格式是否正確。錯誤訊息：{e}")
    st.stop()

exam_status = cfg.get("測驗狀態", "已關閉")
class_name = cfg.get("班級名稱", "未指定班級")
exam_title = cfg.get("測驗名稱", "線上單字測驗")
time_limit_sec = int(float(cfg.get("作答總秒數", 300)))
grace_sec = float(cfg.get("允許切屏寬限秒數", 1.5))
points_per_q = float(cfg.get("每題配分", 5))
full_score = format_num(len(all_questions) * points_per_q)

# =====================================================================
# 🖥️ 老師即時監測後台模式（網址加上 ?admin=1 或點選下方入口進入）
# =====================================================================
is_admin_mode = st.query_params.get("admin") == "1" or st.session_state.admin_auth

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

    # 上方狀態與開關列
    top_c1, top_c2, top_c3 = st.columns([2, 2, 1])
    with top_c1:
        st.markdown(f"**目前測驗：** `{exam_title}`")
        st.markdown(f"**班級 / 題庫：** `{class_name}` ｜ `{current_bank}`")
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
            st.rerun()
        if st.button("🚪 登出", use_container_width=True):
            st.session_state.admin_auth = False
            st.query_params.clear()
            st.rerun()

    # 考場單元、測驗名稱與每題配分切換器
    with st.expander("⚙️ 考場單元、配分與測驗設定切換器", expanded=False):
        with st.form("exam_switcher_form"):
            sw_c1, sw_c2 = st.columns(2)
            with sw_c1:
                curr_idx = bank_sheets.index(current_bank) if current_bank in bank_sheets else 0
                selected_bank = st.selectbox(
                    "📚 選擇出題題庫分頁（自動抓取試算表所有題庫）",
                    options=bank_sheets,
                    index=curr_idx
                )
                new_class_name = st.text_input("🏫 班級名稱", value=class_name)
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
                st.info(f"💡 目前題庫共 **{len(all_questions)} 題**；若維持目前題數，滿分將為 **{format_num(len(all_questions) * new_points_per_q)} 分**。")

            save_cfg_btn = st.form_submit_button("💾 儲存設定並立即套用", type="primary", use_container_width=True)
            if save_cfg_btn:
                update_exam_settings_batch({
                    "目前題庫分頁": selected_bank,
                    "測驗名稱": new_exam_title.strip(),
                    "班級名稱": new_class_name.strip(),
                    "作答總秒數": int(new_time_limit),
                    "每題配分": format_num(new_points_per_q)
                })
                st.success("✅ 已成功更新考場設定與配分！")
                st.rerun()

    st.divider()

    # 教室大螢幕投影 QR Code 區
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
                f"- **防作弊規定：** 離開考試畫面超過 **{grace_sec} 秒** 系統將直接強制交卷鎖定！"
            )

    st.divider()

    # 即時成績與違規統計儀表板
    df_res = load_results_df()
    if not df_res.empty and "測驗名稱" in df_res.columns:
        df_curr = df_res[df_res["測驗名稱"].astype(str).str.strip() == exam_title].copy()
    else:
        df_curr = pd.DataFrame()

    total_sub = len(df_curr)
    cheated_df = df_curr[df_curr["作答狀態"].astype(str).str.contains("違規")] if total_sub > 0 else pd.DataFrame()
    cheated_count = len(cheated_df)
    normal_count = total_sub - cheated_count
    avg_score = round(pd.to_numeric(df_curr["總分"], errors="coerce").mean(), 1) if total_sub > 0 else 0

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("已交卷總人數", f"{total_sub} 人")
    m2.metric("正常交卷", f"{normal_count} 人")
    m3.metric("⚠️ 切屏違規", f"{cheated_count} 人")
    m4.metric("目前平均分", f"{avg_score} 分")

    if cheated_count > 0:
        st.error(f"🚨 **即時違規警示：** 偵測到 **{cheated_count}** 位學生於作答中切換畫面並已強制鎖卷！")
        st.dataframe(
            cheated_df[["交卷時間", "學號", "姓名", "總分", "作答狀態"]],
            use_container_width=True,
            hide_index=True
        )

    st.subheader("📋 即時交卷名單（最新交卷排在最上方）")
    if total_sub > 0:
        st.dataframe(
            df_curr.iloc[::-1][["交卷時間", "學號", "姓名", "總分", "作答狀態", "錯題明細"]],
            use_container_width=True,
            hide_index=True
        )
    else:
        st.info("目前尚無學生交卷，學生送出後點擊上方「🔄 刷新」即可即時查看。")

    st.stop()

# =====================================================================
# 📱 學生端：閱卷與寫入函式（依每題配分計算總分）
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
        expected_