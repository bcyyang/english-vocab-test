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
    /* 隱藏供 JS 觸發的違規強制交卷按鈕 */
    button[kind="secondaryFormSubmit"], div[data-testid="stButton"]:has(button:contains("HIDDEN_VIOLATION_SUBMIT")) {
        position: fixed !important;
        left: -9999px !important;
        opacity: 0 !important;
        pointer-events: none !important;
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

    # 依「答對題數 × 每題配分」計算總分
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
        save_result_to_sheet(row_to_save)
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
            st.rerun()
        st.divider()
        if st.button("🔧 老師監測入口"):
            st.query_params["admin"] = "1"
            st.rerun()
        st.stop()

    st.error(
        "🚨 **考場提醒（請務必留意）：**\n"
        "1. 作答時**請勿點擊任何彈出通知**；建議先從手機螢幕上方往下滑，開啟有 **「月亮圖示」的勿擾模式**（⚠️ 切勿開啟飛機圖示的飛航模式，以免斷網無法交卷）。\n"
        "2. 按下開始測驗後，**嚴禁切換其他 App、切換分頁、跳出瀏覽器或使用分割畫面**。\n"
        f"3. 系統偵測離開考試畫面超過 **{grace_sec} 秒**，將直接判定違規並**強制自動交卷鎖定**！"
    )

    with st.form("login_form"):
        s_id = st.text_input("學號（請輸入完整學號）", placeholder="例如：U11301001")
        s_name = st.text_input("中文姓名", placeholder="例如：王小明")
        submitted = st.form_submit_button("🚀 我已了解規則，開始作答", use_container_width=True, type="primary")

        if submitted:
            if not s_id.strip() or not s_name.strip():
                st.warning("⚠️ 請確實填寫學號與姓名！")
            else:
                client = get_gsheet_client()
                ws_res = client.open(SHEET_NAME).worksheet("成績紀錄")
                existing = ws_res.get_all_records()
                already_taken = any(
                    str(r.get("學號", "")).strip().upper() == s_id.strip().upper()
                    and str(r.get("測驗名稱", "")).strip() == exam_title
                    for r in existing
                )
                if already_taken:
                    st.error("❌ 系統紀錄顯示此學號已完成本次測驗，不可重複作答！若有疑問請舉手向老師反映。")
                else:
                    qs = list(all_questions)
                    random.shuffle(qs)
                    st.session_state.student_id = s_id.strip().upper()
                    st.session_state.student_name = s_name.strip()
                    st.session_state.shuffled_questions = qs
                    st.session_state.start_timestamp = time.time()
                    st.session_state.stage = "exam"
                    st.rerun()

    st.divider()
    if st.button("🔧 老師監測入口"):
        st.query_params["admin"] = "1"
        st.rerun()

# ================= 階段 2：防切屏（時間戳記比對版）＋防翻譯＋防長按複製 =================
elif st.session_state.stage == "exam":
    elapsed = time.time() - st.session_state.start_timestamp
    remaining = max(0, int(time_limit_sec - elapsed))
    if remaining <= 0:
        grade_and_submit(reason="⏰ 時間到自動交卷")
        st.rerun()

    st.subheader(f"✍️ {exam_title}")
    st.info(f"考生：**{st.session_state.student_id} {st.session_state.student_name}** ｜ 每題 **{format_num(points_per_q)} 分**（滿分 {full_score} 分）")

    # 隱藏的 Streamlit 原生按鈕：供前端 JS 偵測切屏違規時直接點擊，繞過 iframe 網址沙盒限制
    if st.button("HIDDEN_VIOLATION_SUBMIT", key="hidden_violation_btn"):
        grade_and_submit(reason="⚠️ 切屏或切換 App 違規強制交卷")
        st.rerun()

    grace_ms = int(grace_sec * 1000)
    anti_cheat_js = f"""
    <div id="timer-box" style="background:#fff3cd; border:1px solid #ffeeba; padding:10px; border-radius:8px; text-align:center; font-family:sans-serif; font-weight:bold; color:#856404; font-size:16px;">
        ⏳ 剩餘作答時間：<span id="countdown">{remaining}</span> 秒
        <button id="fs-btn" onclick="enterFullScreen()" style="margin-left:10px; padding:4px 10px; font-size:13px; border-radius:5px; border:1px solid #856404; background:#fff; color:#856404; cursor:pointer;">
            ⛶ 鎖定全螢幕
        </button>
    </div>
    <script>
    const parentDoc = window.parent.document;
    const parentWin = window.parent;
    const GRACE_MS = {grace_ms};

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

    // 3. 嘗試進入全螢幕
    let wasFullscreen = false;
    function enterFullScreen() {{
        const el = parentDoc.documentElement;
        if (el.requestFullscreen) {{
            el.requestFullscreen().then(() => {{ wasFullscreen = true; }}).catch(() => {{}});
        }} else if (el.webkitRequestFullscreen) {{
            el.webkitRequestFullscreen();
            wasFullscreen = true;
        }}
    }}
    enterFullScreen();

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

    // 5. 絕對時間差偵測（專治手機切到其他 App 時 JS 計時器被系統凍結的問題）
    let leftAt = null;
    let violated = false;

    function fireViolationSubmit() {{
        if (violated) return;
        violated = true;
        // 顯示即時紅色警告遮罩，讓學生切回來的瞬間立刻看到警語
        const banner = document.getElementById('timer-box');
        if (banner) {{
            banner.style.background = '#dc3545';
            banner.style.color = '#ffffff';
            banner.innerText = '🚨 偵測到離開測驗畫面違規！正在強制自動交卷...';
        }}
        // 直接點擊隱藏的 Streamlit 原生違規交卷按鈕
        const buttons = parentDoc.querySelectorAll('button');
        let clicked = false;
        buttons.forEach(b => {{
            if (b.innerText.includes('HIDDEN_VIOLATION_SUBMIT')) {{
                b.click();
                clicked = true;
            }}
        }});
        // 備援：若找不到隱藏按鈕，改點正常交卷按鈕
        if (!clicked) {{
            buttons.forEach(b => {{
                if (b.innerText.includes('確認交卷')) b.click();
            }});
        }}
    }}

    function markLeft() {{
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

    // 每 300 毫秒主動巡檢一次狀態與時間差（只要手機切回螢幕或還沒凍結就會立刻抓到）
    setInterval(function() {{
        if (parentDoc.hidden || !parentDoc.hasFocus()) {{
            markLeft();
        }}
        if (leftAt && (Date.now() - leftAt >= GRACE_MS)) {{
            fireViolationSubmit();
        }}
    }}, 300);

    parentDoc.addEventListener('visibilitychange', function() {{
        if (parentDoc.hidden) {{
            markLeft();
        }} else {{
            checkReturn();
        }}
    }});

    parentWin.addEventListener('blur', markLeft);
    parentWin.addEventListener('pagehide', markLeft);
    parentWin.addEventListener('focus', checkReturn);
    parentWin.addEventListener('pageshow', checkReturn);

    parentDoc.addEventListener('fullscreenchange', function() {{
        if (parentDoc.fullscreenElement) {{
            wasFullscreen = true;
            checkReturn();
        }} else if (wasFullscreen) {{
            markLeft();
        }}
    }});

    // 6. 倒數計時器（同樣改用絕對時間差，避免手機鎖屏後時間不準）
    const endTime = Date.now() + ({remaining} * 1000);
    const cdEl = document.getElementById('countdown');
    const timerInterval = setInterval(function() {{
        const secsLeft = Math.max(0, Math.ceil((endTime - Date.now()) / 1000));
        if (secsLeft <= 0) {{
            clearInterval(timerInterval);
            cdEl.innerText = "0 (正在自動交卷...)";
            const buttons = parentDoc.querySelectorAll('button');
            buttons.forEach(b => {{
                if (b.innerText.includes('確認交卷')) b.click();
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
    components.html(anti_cheat_js, height=65)

    # 題目作答區：加上 notranslate 與 no-copy-zone 徹底封鎖長按選取與複製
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