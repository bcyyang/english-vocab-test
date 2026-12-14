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

# 隱藏 Streamlit 預設選單與頁尾，減少手機畫面干擾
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

def load_exam_data():
    client = get_gsheet_client()
    sh = client.open(SHEET_NAME)
    
    # 讀取考場設定
    ws_cfg = sh.worksheet("考場設定")
    cfg_records = ws_cfg.get_all_records()
    cfg = {str(row["參數"]).strip(): str(row["設定值"]).strip() for row in cfg_records if row.get("參數")}
    
    # 讀取題庫（僅需 題號、句子、正解 三欄）
    ws_q = sh.worksheet("題庫")
    q_records = ws_q.get_all_records()
    questions = [
        {
            "id": str(r["題號"]).strip(),
            "sentence": str(r["句子"]).strip(),
            "answers": [ans.strip().lower() for ans in str(r["正解"]).split("|") if ans.strip()]
        }
        for r in q_records if str(r.get("句子", "")).strip()
    ]
    return cfg, questions

def save_result_to_sheet(row_data):
    client = get_gsheet_client()
    sh = client.open(SHEET_NAME)
    ws_res = sh.worksheet("成績紀錄")
    ws_res.append_row(row_data, value_input_option="USER_ENTERED")

# ================= 狀態初始化 =================
if "stage" not in st.session_state:
    st.session_state.stage = "login"       # login -> exam -> submitted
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
if "wrong_summary" not in st.session_state:
    st.session_state.wrong_summary = ""

# 載入考場設定與題庫
try:
    cfg, all_questions = load_exam_data()
except Exception as e:
    st.error(f"⚠️ 無法讀取測驗資料庫，請確認 Google Sheet 共用權限與 Secrets 設定。錯誤訊息：{e}")
    st.stop()

exam_status = cfg.get("測驗狀態", "已關閉")
class_name = cfg.get("班級名稱", "未指定班級")
exam_title = cfg.get("測驗名稱", "線上單字測驗")
time_limit_sec = int(float(cfg.get("作答總秒數", 300)))
grace_sec = float(cfg.get("允許切屏寬限秒數", 1.5))

# ================= 閱卷與寫入函式 =================
def grade_and_submit(reason="正常交卷"):
    if st.session_state.stage == "submitted":
        return
    
    questions = st.session_state.shuffled_questions
    total_q = len(questions)
    correct_count = 0
    wrong_list = []

    for q in questions:
        user_ans = st.session_state.get(f"ans_{q['id']}", "").strip().lower()
        if user_ans in q["answers"]:
            correct_count += 1
        else:
            disp_ans = user_ans if user_ans else "(未作答)"
            wrong_list.append(f"Q{q['id']}:{disp_ans}→{'/'.join(q['answers'])}")

    score = round((correct_count / total_q) * 100) if total_q > 0 else 0
    wrong_str = " | ".join(wrong_list) if wrong_list else "全對"
    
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
        wrong_str
    ]

    try:
        save_result_to_sheet(row_to_save)
    except Exception as e:
        st.error(f"成績寫入失敗，請立刻舉手向老師反映並保留此畫面截圖：{e}")

    st.session_state.final_score = score
    st.session_state.wrong_summary = wrong_str
    st.session_state.submit_reason = reason
    st.session_state.stage = "submitted"

# ================= 階段 1：登入與規則確認 =================
if st.session_state.stage == "login":
    st.title(f"📝 {exam_title}")
    st.caption(f"班級：{class_name} ｜ 總題數：{len(all_questions)} 題 ｜ 限時：{time_limit_sec // 60} 分 {time_limit_sec % 60} 秒")

    if exam_status != "開放中":
        st.warning("🔒 目前測驗尚未開放（或已結束），請聽從老師指示再重新整理頁面。")
        if st.button("🔄 重新整理狀態"):
            st.rerun()
        st.stop()

    st.error(
        "🚨 **防作弊考場規則（請務必遵守）：**\n"
        "1. 考前請先開啟手機 **「勿擾模式」**，避免通訊軟體通知彈出。\n"
        "2. 按下開始測驗後，**嚴禁切換分頁、跳出瀏覽器、下拉通知欄或使用分割畫面**。\n"
        f"3. 系統偵測離開考試畫面超過 **{grace_sec} 秒**，將直接判定違規並**強制自動交卷鎖定**！"
    )

    with st.form("login_form"):
        s_id = st.text_input("學號（請輸入完整學號）", placeholder="例如：U11301001")
        s_name = st.text_input("中文姓名", placeholder="例如：王小明")
        submitted = st.form_submit_button("🚀 我已開啟勿擾模式，開始作答", use_container_width=True, type="primary")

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

# ================= 階段 2：防切屏作答畫面 =================
elif st.session_state.stage == "exam":
    if st.query_params.get("cheated") == "1":
        st.query_params.clear()
        grade_and_submit(reason="⚠️ 切屏違規強制交卷")
        st.rerun()

    elapsed = time.time() - st.session_state.start_timestamp
    remaining = max(0, int(time_limit_sec - elapsed))
    if remaining <= 0:
        grade_and_submit(reason="⏰ 時間到自動交卷")
        st.rerun()

    st.subheader(f"✍️ {exam_title}")
    st.info(f"考生：**{st.session_state.student_id} {st.session_state.student_name}** ｜ ⚠️ 請勿切換視窗，請輸入**完整單字**")

    grace_ms = int(grace_sec * 1000)
    anti_cheat_js = f"""
    <div id="timer-box" style="background:#fff3cd; border:1px solid #ffeeba; padding:10px; border-radius:8px; text-align:center; font-family:sans-serif; font-weight:bold; color:#856404; font-size:16px;">
        ⏳ 剩餘作答時間：<span id="countdown">{remaining}</span> 秒
    </div>
    <script>
    (function() {{
        const parentDoc = window.parent.document;
        const parentWin = window.parent;

        function disableAutocomplete() {{
            const inputs = parentDoc.querySelectorAll('input[type="text"]');
            inputs.forEach(inp => {{
                inp.setAttribute('autocomplete', 'off');
                inp.setAttribute('autocorrect', 'off');
                inp.setAttribute('autocapitalize', 'none');
                inp.setAttribute('spellcheck', 'false');
            }});
        }}
        disableAutocomplete();
        setInterval(disableAutocomplete, 1000);

        let leaveTimer = null;
        function triggerViolation() {{
            const url = new URL(parentWin.location.href);
            url.searchParams.set('cheated', '1');
            parentWin.location.href = url.toString();
        }}

        function handleLeave() {{
            if (!leaveTimer) {{
                leaveTimer = setTimeout(triggerViolation, {grace_ms});
            }}
        }}

        function handleReturn() {{
            if (leaveTimer) {{
                clearTimeout(leaveTimer);
                leaveTimer = null;
            }}
        }}

        parentDoc.addEventListener('visibilitychange', function() {{
            if (parentDoc.hidden) {{
                handleLeave();
            }} else {{
                handleReturn();
            }}
        }});

        parentWin.addEventListener('blur', handleLeave);
        parentWin.addEventListener('focus', handleReturn);

        let timeLeft = {remaining};
        const cdEl = document.getElementById('countdown');
        const timerInterval = setInterval(function() {{
            timeLeft -= 1;
            if (timeLeft <= 0) {{
                clearInterval(timerInterval);
                cdEl.innerText = "0 (正在自動交卷...)";
                const buttons = parentDoc.querySelectorAll('button');
                buttons.forEach(b => {{
                    if (b.innerText.includes('確認交卷')) b.click();
                }});
            }} else {{
                cdEl.innerText = timeLeft;
                if (timeLeft <= 30) {{
                    document.getElementById('timer-box').style.background = '#f8d7da';
                    document.getElementById('timer-box').style.color = '#721c24';
                }}
            }}
        }}, 1000);
    }})();
    </script>
    """
    components.html(anti_cheat_js, height=60)

    # 題目作答區（僅顯示句子與前後提示字母）
    for idx, q in enumerate(st.session_state.shuffled_questions, 1):
        st.markdown(f"**{idx}. {q['sentence']}**")
        st.text_input(
            label=f"第 {idx} 題答案",
            key=f"ans_{q['id']}",
            placeholder="請輸入完整英文單字...",
            label_visibility="collapsed"
        )
        st.divider()

    if st.button("✅ 確認交卷（送出後無法修改）", type="primary", use_container_width=True):
        grade_and_submit(reason="正常交卷")
        st.rerun()

# ================= 階段 3：交卷鎖定與成績顯示 =================
elif st.session_state.stage == "submitted":
    if "違規" in st.session_state.submit_reason:
        st.error(f"🚨 **{st.session_state.submit_reason}**！系統偵測到您於作答期間離開測驗畫面，已強制鎖定並送出成績。")
    else:
        st.success(f"🎉 **{st.session_state.submit_reason}**！成績已自動登錄至老師成績表。")

    st.metric(
        label=f"考生：{st.session_state.student_id} {st.session_state.student_name}",
        value=f"{st.session_state.final_score} 分"
    )
    st.write(f"**錯題檢討：** {st.session_state.wrong_summary}")
    st.caption("請將手機平放桌面，等待全班測驗結束。")