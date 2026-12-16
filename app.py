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
    /* 讓唯讀（disabled）的考生姓名欄位文字顯示為清晰的純黑色 */
    .stTextInput input:disabled {
        color: #000000 !important;
        -webkit-text-fill-color: #000000 !important;
        opacity: 1 !important;
        font-weight: 600 !important;
        background-color: #f8f9fa !important;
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
EXPECTED_RES_HEADERS = ["交卷時間", "班級", "測驗名稱", "學號", "姓名", "總分", "作答狀態", "錯題明細"]

def format_num(val):
    """整數顯示為整數（如 85），有小數則保留小數（如 87.5）"""
    f_val = round(float(val), 2)
    return int(f_val) if f_val.is_integer() else f_val

def ensure_results_headers(ws_res):
    """確保「成績紀錄」分頁具備標準 8 欄標題，避免欄位錯位導致後台撈不到資料"""
    all_vals = ws_res.get_all_values()
    if not all_vals:
        ws_res.append_row(EXPECTED_RES_HEADERS, value_input_option="USER_ENTERED")
        return
    first_row = [str(c).strip() for c in all_vals[0]]
    if "班級" not in first_row and "測驗名稱" in first_row:
        ws_res.insert_cols([["班級"] + ["未指定班級"] * (len(all_vals) - 1)], col=2)
    elif first_row[:8] != EXPECTED_RES_HEADERS:
        ws_res.update("A1:H1", [EXPECTED_RES_HEADERS], value_input_option="USER_ENTERED")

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
            if t not in SYSTEM_SHEETS and t not in roster_sheets and not t.startswith("總成績")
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
    load_exam_data.clear()

def lock_student_seat(class_name, exam_title, student_id, student_name):
    """入場即鎖定學號：遇到短暫 API 流量尖峰會自動重試，確保學生順利入場"""
    for attempt in range(3):
        try:
            client = get_gsheet_client()
            sh = client.open(SHEET_NAME)
            ws_res = sh.worksheet("成績紀錄")
            ensure_results_headers(ws_res)
            existing = ws_res.get_all_records()
            
            for r in existing:
                r_id = str(r.get("學號", "")).strip().upper()
                r_exam = str(r.get("測驗名稱", "")).strip()
                r_class = str(r.get("班級", class_name)).strip()
                if r_id == student_id and r_exam == exam_title and r_class == class_name:
                    status_txt = str(r.get("作答狀態", "")).strip()
                    if "作答中" in status_txt:
                        return False, "❌ 此學號目前正在另一台裝置作答中！同一時段不可重複登入使用（若為誤退重考，請先請老師在後台退回您的紀錄）。"
                    else:
                        return False, "❌ 系統紀錄顯示此學號已完成本次測驗，不可重複作答！（若為誤觸交卷，請向老師申請退回重考）"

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
            load_results_df.clear()
            return True, "OK"
        except Exception as e:
            if "429" in str(e) and attempt < 2:
                time.sleep(1.5 + random.uniform(0.2, 1.0))
                continue
            raise e

def update_in_progress_warning(class_name, exam_title, student_id, warn_count):
    """更新「作答中」學生的違規警告次數，讓老師監測看板即時掌握誰被警告過"""
    try:
        client = get_gsheet_client()
        sh = client.open(SHEET_NAME)
        ws_res = sh.worksheet("成績紀錄")
        all_values = ws_res.get_all_values()
        for idx in range(len(all_values) - 1, 0, -1):
            row = all_values[idx]
            if len(row) >= 7:
                if (str(row[1]).strip() == class_name and
                    str(row[2]).strip() == exam_title and
                    str(row[3]).strip().upper() == student_id.upper() and
                    "作答中" in str(row[6])):
                    ws_res.update_cell(idx + 1, 7, f"⏳ 作答中（⚠️ 已切屏警告 {warn_count}/2 次）")
                    load_results_df.clear()
                    break
    except Exception:
        pass

def get_class_summary_worksheet(sh, class_name, create_if_missing=False):
    """專屬尋找「總成績_<班級名稱>」分頁（絕不寫入共用總成績表）"""
    all_ws = sh.worksheets()
    title_map = {ws.title.strip(): ws for ws in all_ws}
    clean_cls = class_name.strip()

    candidates = [
        f"總成績_{clean_cls}",
        f"總成績-{clean_cls}",
        f"總成績表_{clean_cls}",
        f"總成績表-{clean_cls}"
    ]
    for cand in candidates:
        if cand in title_map:
            return title_map[cand]

    for t, ws in title_map.items():
        if "總成績" in t and clean_cls and clean_cls in t:
            return ws

    if create_if_missing and clean_cls:
        new_ws = sh.add_worksheet(title=f"總成績_{clean_cls}", rows=200, cols=25)
        new_ws.append_row(["學號", "姓名"], value_input_option="USER_ENTERED")
        return new_ws

    return None

def sync_single_score_to_summary(sh, class_name, exam_title, student_id, student_name, score):
    """將單筆交卷成績直接寫入「總成績_<班級名稱>」對應學號與測驗欄位（保留原有公式欄）"""
    ws_sum = get_class_summary_worksheet(sh, class_name, create_if_missing=True)
    if not ws_sum:
        return

    all_vals = ws_sum.get_all_values()
    if not all_vals:
        ws_sum.append_row(["學號", "姓名", exam_title], value_input_option="USER_ENTERED")
        all_vals = ws_sum.get_all_values()

    headers = [str(h).strip() for h in all_vals[0]]
    id_col_idx = headers.index("學號") if "學號" in headers else (1 if "班級" in headers else 0)
    name_col_idx = headers.index("姓名") if "姓名" in headers else (id_col_idx + 1)
    class_col_idx = headers.index("班級") if "班級" in headers else None

    if exam_title in headers:
        exam_col_idx = headers.index(exam_title)
    else:
        exam_col_idx = len(headers)
        ws_sum.update_cell(1, exam_col_idx + 1, exam_title)

    target_row_num = None
    for r_idx in range(1, len(all_vals)):
        row = all_vals[r_idx]
        r_id = str(row[id_col_idx]).strip().upper() if len(row) > id_col_idx else ""
        if r_id == student_id.upper():
            target_row_num = r_idx + 1
            break

    if target_row_num:
        ws_sum.update_cell(target_row_num, exam_col_idx + 1, score)
    else:
        new_row = [""] * (exam_col_idx + 1)
        if class_col_idx is not None:
            new_row[class_col_idx] = class_name
        if id_col_idx < len(new_row):
            new_row[id_col_idx] = student_id.upper()
        if name_col_idx < len(new_row):
            new_row[name_col_idx] = student_name
        new_row[exam_col_idx] = score
        ws_sum.append_row(new_row, value_input_option="USER_ENTERED")

def sync_all_exam_scores_to_summary(class_name, exam_title, roster_dict):
    """老師後台一鍵同步整班成績至「總成績_<班級名稱>」（逐格精準更新，不破壞您原本的試算表公式）"""
    client = get_gsheet_client()
    sh = client.open(SHEET_NAME)
    ws_sum = get_class_summary_worksheet(sh, class_name, create_if_missing=True)

    ws_res = sh.worksheet("成績紀錄")
    ensure_results_headers(ws_res)
    res_records = ws_res.get_all_records()

    score_map = {}
    name_map = dict(roster_dict)
    for r in res_records:
        r_cls = str(r.get("班級", class_name)).strip()
        r_ex = str(r.get("測驗名稱", "")).strip()
        r_id = str(r.get("學號", "")).strip().upper()
        r_nm = str(r.get("姓名", "")).strip()
        r_st = str(r.get("作答狀態", "")).strip()
        if r_cls == class_name and r_ex == exam_title and r_id and "作答中" not in r_st:
            score_map[r_id] = r.get("總分", 0)
            if r_nm:
                name_map[r_id] = r_nm

    all_vals = ws_sum.get_all_values()
    if not all_vals:
        ws_sum.append_row(["學號", "姓名", exam_title], value_input_option="USER_ENTERED")
        all_vals = ws_sum.get_all_values()

    headers = [str(h).strip() for h in all_vals[0]]
    id_col_idx = headers.index("學號") if "學號" in headers else (1 if "班級" in headers else 0)
    name_col_idx = headers.index("姓名") if "姓名" in headers else (id_col_idx + 1)
    class_col_idx = headers.index("班級") if "班級" in headers else None

    if exam_title in headers:
        exam_col_idx = headers.index(exam_title)
    else:
        exam_col_idx = len(headers)
        ws_sum.update_cell(1, exam_col_idx + 1, exam_title)

    col_letter = gspread.utils.rowcol_to_a1(1, exam_col_idx + 1).rstrip("1")
    existing_ids = {}
    for r_idx in range(1, len(all_vals)):
        row = all_vals[r_idx]
        r_id = str(row[id_col_idx]).strip().upper() if len(row) > id_col_idx else ""
        if r_id:
            existing_ids[r_id] = r_idx + 1

    cell_updates = []
    for sid, sc in score_map.items():
        if sid in existing_ids:
            cell_updates.append({
                "range": f"{col_letter}{existing_ids[sid]}",
                "values": [[sc]]
            })

    if cell_updates:
        ws_sum.batch_update(cell_updates, value_input_option="USER_ENTERED")

    all_target_ids = list(roster_dict.keys()) + [sid for sid in score_map.keys() if sid not in roster_dict]
    rows_to_append = []
    for sid in all_target_ids:
        if sid not in existing_ids:
            new_row = [""] * (exam_col_idx + 1)
            if class_col_idx is not None:
                new_row[class_col_idx] = class_name
            if id_col_idx < len(new_row):
                new_row[id_col_idx] = sid
            if name_col_idx < len(new_row):
                new_row[name_col_idx] = name_map.get(sid, "")
            if sid in score_map:
                new_row[exam_col_idx] = score_map[sid]
            rows_to_append.append(new_row)

    if rows_to_append:
        ws_sum.append_rows(rows_to_append, value_input_option="USER_ENTERED")

    return len(score_map), ws_sum.title

def reset_single_student_record(class_name, exam_title, target_student_id):
    """退回單一學生紀錄：移除該生在「成績紀錄」的本場作答/交卷紀錄，並清空「總成績_<班級>」該格分數，允許重新入場重考"""
    client = get_gsheet_client()
    sh = client.open(SHEET_NAME)
    ws_res = sh.worksheet("成績紀錄")
    ensure_results_headers(ws_res)
    all_vals = ws_res.get_all_values()
    if len(all_vals) <= 1:
        return 0

    clean_target_id = target_student_id.strip().upper()
    header = all_vals[0]
    kept_rows = [header]
    deleted_count = 0

    for row in all_vals[1:]:
        r_class = str(row[1]).strip() if len(row) > 1 else ""
        r_exam = str(row[2]).strip() if len(row) > 2 else ""
        r_id = str(row[3]).strip().upper() if len(row) > 3 else ""
        if (r_class == class_name or r_class == "未指定班級") and r_exam == exam_title and r_id == clean_target_id:
            deleted_count += 1
        else:
            kept_rows.append(row)

    if deleted_count > 0:
        ws_res.clear()
        ws_res.update("A1", kept_rows, value_input_option="USER_ENTERED")
        load_results_df.clear()

        try:
            ws_sum = get_class_summary_worksheet(sh, class_name, create_if_missing=False)
            if ws_sum:
                sum_vals = ws_sum.get_all_values()
                if sum_vals:
                    headers = [str(h).strip() for h in sum_vals[0]]
                    id_col_idx = headers.index("學號") if "學號" in headers else (1 if "班級" in headers else 0)
                    if exam_title in headers:
                        exam_col_idx = headers.index(exam_title)
                        for r_idx in range(1, len(sum_vals)):
                            s_row = sum_vals[r_idx]
                            s_id = str(s_row[id_col_idx]).strip().upper() if len(s_row) > id_col_idx else ""
                            if s_id == clean_target_id:
                                ws_sum.update_cell(r_idx + 1, exam_col_idx + 1, "")
                                break
        except Exception:
            pass

    return deleted_count

def clear_current_exam_records(class_name, exam_title):
    """清理本班本場測驗在「成績紀錄」中的所有紀錄（不影響其他班級或其他測驗）"""
    client = get_gsheet_client()
    sh = client.open(SHEET_NAME)
    ws_res = sh.worksheet("成績紀錄")
    ensure_results_headers(ws_res)
    all_vals = ws_res.get_all_values()
    if len(all_vals) <= 1:
        return 0

    header = all_vals[0]
    kept_rows = [header]
    deleted_count = 0

    for row in all_vals[1:]:
        r_class = str(row[1]).strip() if len(row) > 1 else ""
        r_exam = str(row[2]).strip() if len(row) > 2 else ""
        if r_class == class_name and r_exam == exam_title:
            deleted_count += 1
        else:
            kept_rows.append(row)

    ws_res.clear()
    ws_res.update("A1", kept_rows, value_input_option="USER_ENTERED")
    load_results_df.clear()
    return deleted_count

def save_or_update_result_to_sheet(row_data):
    """交卷寫入「成績紀錄」並同步寫入「總成績_<班級>」：遇 429 流量尖峰自動重試 3 次"""
    for attempt in range(3):
        try:
            client = get_gsheet_client()
            sh = client.open(SHEET_NAME)
            ws_res = sh.worksheet("成績紀錄")
            ensure_results_headers(ws_res)
            all_values = ws_res.get_all_values()
            
            target_class = str(row_data[1]).strip()
            target_exam = str(row_data[2]).strip()
            target_id = str(row_data[3]).strip().upper()
            target_name = str(row_data[4]).strip()
            target_score = row_data[5]

            updated_existing = False
            for idx in range(len(all_values) - 1, 0, -1):
                row = all_values[idx]
                if len(row) >= 7:
                    if (str(row[1]).strip() == target_class and
                        str(row[2]).strip() == target_exam and
                        str(row[3]).strip().upper() == target_id and
                        "作答中" in str(row[6])):
                        row_num = idx + 1
                        ws_res.update(f"A{row_num}:H{row_num}", [row_data], value_input_option="USER_ENTERED")
                        updated_existing = True
                        break

            if not updated_existing:
                ws_res.append_row(row_data, value_input_option="USER_ENTERED")

            load_results_df.clear()

            try:
                sync_single_score_to_summary(sh, target_class, target_exam, target_id, target_name, target_score)
            except Exception:
                pass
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
    ensure_results_headers(ws_res)
    records = ws_res.get_all_records()
    return pd.DataFrame(records) if records else pd.DataFrame()

@st.fragment(run_every="10s")
def render_live_monitor_panel(exam_title, class_name, current_class_roster):
    """老師後台即時監測數據區塊：每 10 秒由伺服器端自動抓取最新交卷與作答狀態"""
    load_results_df.clear()
    df_res = load_results_df()

    tw_tz = timezone(timedelta(hours=8))
    now_disp = datetime.now(tw_tz).strftime("%H:%M:%S")
    st.caption(f"🟢 系統每 10 秒自動更新考場即時動態（最後更新時間：`{now_disp}`）")

    if not df_res.empty and "測驗名稱" in df_res.columns:
        df_res["測驗名稱_clean"] = df_res["測驗名稱"].astype(str).str.strip()
        if "班級" in df_res.columns:
            df_res["班級_clean"] = df_res["班級"].astype(str).str.strip()
            df_curr = df_res[
                (df_res["測驗名稱_clean"] == exam_title.strip()) &
                ((df_res["班級_clean"] == class_name.strip()) | (df_res["班級_clean"] == "未指定班級"))
            ].copy()
        else:
            df_curr = df_res[df_res["測驗名稱_clean"] == exam_title.strip()].copy()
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
        st.error(f"🚨 **即時違規警示：** 偵測到 **{cheated_count}** 位學生於作答中切換畫面累計達 3 次並已強制鎖卷！")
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
        st.info("目前尚無學生入場或交卷（畫面每 10 秒自動更新，不需手動重整）。")
        if not df_res.empty:
            with st.expander("🔍 檢視資料庫所有紀錄（排查班級或測驗名稱是否不同）", expanded=False):
                st.dataframe(df_res.iloc[::-1].head(10), use_container_width=True, hide_index=True)

@st.fragment(run_every="10s")
def render_student_post_submit_panel(default_points_per_q):
    """學生交卷後等待與正解對照區塊：每 10 秒由伺服器端原生檢查測驗是否已關閉（不依賴手機 JS 點擊）"""
    try:
        latest_cfg, _, _, _, _, _ = load_exam_data()
        live_status = latest_cfg.get("測驗狀態", "開放中")
    except Exception:
        live_status = "開放中"

    if live_status == "開放中":
        tw_tz = timezone(timedelta(hours=8))
        now_disp = datetime.now(tw_tz).strftime("%H:%M:%S")
        st.info(
            "🔒 **考試尚在進行中：** 為維護考場公平，目前暫不顯示題目與正確答案。\n\n"
            f"🟢 系統每 10 秒自動偵測老師是否已關閉測驗（最後檢查：`{now_disp}`），老師結束測驗後畫面將自動顯示您的完整答題記錄與正解，無需手動重新整理。\n\n"
            "💡 若為**不小心誤觸交卷**，請舉手向老師申請「退回紀錄」，退回後點下方「老師已退回，點此返回重考」即可。"
        )
        col_chk, col_retest = st.columns(2)
        with col_chk:
            if st.button("🔄 立即手動檢查是否已開放看正解", use_container_width=True):
                load_exam_data.clear()
                st.rerun(scope="fragment")
        with col_retest:
            if st.button("🔁 老師已退回，點此返回重考", use_container_width=True):
                load_results_df.clear()
                st.session_state.stage = "login"
                st.session_state.shuffled_questions = []
                st.session_state.start_timestamp = None
                st.session_state.locked_exam_meta = None
                st.session_state.student_review_records = []
                st.rerun()
    else:
        st.subheader("📖 個人答題記錄與正確答案對照表")
        st.caption("老師已結束本次測驗，以下為您剛才的作答內容與標準答案：")
        records = st.session_state.get("student_review_records", [])
        if records:
            for rec in records:
                pts_badge = f"（得 {rec.get('earned_points', 0)} / {rec.get('max_points', format_num(default_points_per_q))} 分）"
                if rec["is_correct"]:
                    st.markdown(
                        f"✅ **第 {rec['num']} 題：** {rec['sentence']} {pts_badge}<br/>"
                        f"<span style='color:#155724; margin-left:1.5em;'>你的作答：<b>{rec['user_ans']}</b>（全對）</span>",
                        unsafe_allow_html=True
                    )
                elif rec.get("is_partial"):
                    st.markdown(
                        f"⚠️ **第 {rec['num']} 題：** {rec['sentence']} {pts_badge}<br/>"
                        f"<span style='color:#856404; margin-left:1.5em;'>你的作答：<b>{rec['user_ans']}</b> ｜ 正確答案：<b style='color:#0c5460;'>{rec['correct_ans']}</b></span>",
                        unsafe_allow_html=True
                    )
                else:
                    st.markdown(
                        f"❌ **第 {rec['num']} 題：** {rec['sentence']} {pts_badge}<br/>"
                        f"<span style='color:#721c24; margin-left:1.5em;'>你的作答：<s>{rec['user_ans']}</s> ｜ 正確答案：<b style='color:#0c5460;'>{rec['correct_ans']}</b></span>",
                        unsafe_allow_html=True
                    )
                st.divider()
        else:
            st.caption("（無詳細作答紀錄可顯示）")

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
if "student_review_records" not in st.session_state:
    st.session_state.student_review_records = []
if "violation_warnings" not in st.session_state:
    st.session_state.violation_warnings = 0

is_admin_mode = st.query_params.get("admin") == "1" or st.session_state.admin_auth

if not is_admin_mode and st.session_state.stage == "exam" and st.session_state.locked_exam_meta:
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
    if st.session_state.stage == "submitted" and st.session_state.locked_exam_meta:
        meta = st.session_state.locked_exam_meta
        class_name = meta["class_name"]
        exam_title = meta["exam_title"]
        time_limit_sec = meta["time_limit_sec"]
        grace_sec = meta["grace_sec"]
        points_per_q = meta["points_per_q"]
        full_score = meta["full_score"]
    else:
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
        st.markdown(f"**配分規則：** `{len(all_questions)} 題 × {format_num(points_per_q)} 分 = 滿分 {full_score} 分`（多格題按格數均分）")
    with top_c2:
        if exam_status == "開放中":
            st.success("🟢 考場狀態：**開放中**（學生交卷後暫隱藏正解）")
            if st.button("🔒 立即關閉測驗（並開放已交卷學生看正解）", use_container_width=True):
                update_exam_settings_batch({"測驗狀態": "已關閉"})
                st.rerun()
        else:
            st.warning("🔴 考場狀態：**已關閉**（已交卷學生可查看答題記錄與正解）")
            if st.button("🟢 立即開放測驗", type="primary", use_container_width=True):
                update_exam_settings_batch({"測驗狀態": "開放中"})
                st.rerun()
    with top_c3:
        if st.button("🔄 刷新", use_container_width=True):
            load_exam_data.clear()
            load_results_df.clear()
            st.rerun()
        if st.button("🚪 登出", use_container_width=True):
            st.session_state.admin_auth = False
            st.query_params.clear()
            st.rerun()

    tool_c1, tool_c2 = st.columns(2)
    with tool_c1:
        with st.expander(f"📤 同步成績至「總成績_{class_name}」", expanded=False):
            st.caption(f"將「**{class_name} - {exam_title}**」所有已交卷分數寫入「`總成績_{class_name}`」對應學號欄位。")
            if st.button(f"📊 立即同步至「總成績_{class_name}」", use_container_width=True, type="primary"):
                with st.spinner(f"正在同步成績至「總成績_{class_name}」..."):
                    synced_cnt, target_tab = sync_all_exam_scores_to_summary(class_name, exam_title, current_class_roster)
                st.success(f"✅ 已成功同步 **{synced_cnt}** 筆「{exam_title}」成績至「**{target_tab}**」！")
    with tool_c2:
        with st.expander("🔄 退回單一學生重考 / 清理考場", expanded=False):
            st.markdown("**1️⃣ 退回單一學生紀錄（允許該生重新入場重考）**")
            df_admin_res = load_results_df()
            curr_student_options = {}
            if not df_admin_res.empty and "測驗名稱" in df_admin_res.columns and "學號" in df_admin_res.columns:
                df_admin_res["測驗名稱_clean"] = df_admin_res["測驗名稱"].astype(str).str.strip()
                if "班級" in df_admin_res.columns:
                    df_admin_res["班級_clean"] = df_admin_res["班級"].astype(str).str.strip()
                    sub_admin = df_admin_res[
                        (df_admin_res["測驗名稱_clean"] == exam_title.strip()) &
                        ((df_admin_res["班級_clean"] == class_name.strip()) | (df_admin_res["班級_clean"] == "未指定班級"))
                    ]
                else:
                    sub_admin = df_admin_res[df_admin_res["測驗名稱_clean"] == exam_title.strip()]

                for _, r in sub_admin.iloc[::-1].iterrows():
                    sid = str(r.get("學號", "")).strip().upper()
                    snm = str(r.get("姓名", "")).strip()
                    sst = str(r.get("作答狀態", "")).strip()
                    ssc = r.get("總分", "")
                    if sid and sid not in curr_student_options:
                        curr_student_options[sid] = f"{sid} {snm}（{ssc}分｜{sst}）"

            if curr_student_options:
                selected_reset_sid = st.selectbox(
                    "選擇要取消交卷／退回重考的學生",
                    options=list(curr_student_options.keys()),
                    format_func=lambda x: curr_student_options[x],
                    key="reset_single_student_select"
                )
                if st.button("↩️ 取消該生交卷紀錄（允許重新入場重考）", type="primary", use_container_width=True):
                    with st.spinner("正在退回該生紀錄..."):
                        del_single = reset_single_student_record(class_name, exam_title, selected_reset_sid)
                    if del_single > 0:
                        st.success(f"✅ 已退回 **{curr_student_options[selected_reset_sid]}**！請通知該生重新掃碼或點「返回重考」即可作答。")
                        time.sleep(1)
                        st.rerun()
                    else:
                        st.warning("找不到該生紀錄，可能已經退回過了。")
            else:
                st.caption("目前本場測驗尚無學生作答或交卷紀錄可退回。")

            st.divider()
            st.markdown("**2️⃣ 清理整場考場（重置全班本場作答紀錄）**")
            st.caption(f"僅清除「**{class_name} - {exam_title}**」在「成績紀錄」中的所有作答紀錄，不影響其他班級或其他單元。")
            confirm_clean = st.checkbox("我確認要清空全班本場測驗的所有作答與交卷紀錄", key="confirm_clean_chk")
            if st.button("🗑️ 執行清理整場考場", use_container_width=True, disabled=not confirm_clean):
                with st.spinner("正在清理本場考場紀錄..."):
                    del_cnt = clear_current_exam_records(class_name, exam_title)
                st.success(f"✅ 已清空 **{del_cnt}** 筆紀錄！所有學生可重新入場作答。")
                time.sleep(1)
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
                    "🎯 每題配分（單題分數，支援小數如 2.5；雙格題自動切半計分）",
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

    with st.expander("📱 展開教室大螢幕投影 QR Code 與學生考場網址（支援手機／筆電入場）", expanded=(exam_status == "開放中")):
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
                f"- **題數與配分：** 共 {len(all_questions)} 題，每題 {format_num(points_per_q)} 分（滿分 {full_score} 分；多格題按格數均分）\n"
                f"- **作答限時：** {time_limit_sec // 60} 分 {time_limit_sec % 60} 秒\n"
                f"- **防作弊規定：** 離開考試畫面或退出全螢幕超過 **{grace_sec} 秒**，前 2 次跳出警告，**第 3 次直接強制交卷鎖定**！"
            )
            url_copy_html = """
            <div style="margin-top:8px; font-family:sans-serif;">
                <div style="font-size:13px; color:#555; margin-bottom:4px; font-weight:bold;">🔗 學生考場專屬網址（可貼至 TronClass / 群組供筆電開啟）：</div>
                <div style="display:flex; gap:6px; align-items:center;">
                    <input id="student-url-box" type="text" readonly
                        style="flex:1; padding:7px 10px; font-size:13px; border:1px solid #ccc; border-radius:6px; background:#f8f9fa; color:#212529;" />
                    <button id="copy-url-btn" onclick="copyStudentUrl()"
                        style="padding:7px 12px; font-size:13px; font-weight:bold; border:none; border-radius:6px; background:#0d6efd; color:#fff; cursor:pointer; white-space:nowrap;">
                        📋 複製網址
                    </button>
                </div>
            </div>
            <script>
                const cleanUrl = window.parent.location.origin + window.parent.location.pathname;
                document.getElementById("student-url-box").value = cleanUrl;
                function copyStudentUrl() {
                    const box = document.getElementById("student-url-box");
                    box.select();
                    box.setSelectionRange(0, 99999);
                    if (navigator.clipboard && navigator.clipboard.writeText) {
                        navigator.clipboard.writeText(cleanUrl);
                    } else {
                        document.execCommand("copy");
                    }
                    const btn = document.getElementById("copy-url-btn");
                    btn.innerText = "✅ 已複製！";
                    btn.style.background = "#198754";
                    setTimeout(() => {
                        btn.innerText = "📋 複製網址";
                        btn.style.background = "#0d6efd";
                    }, 2000);
                }
            </script>
            """
            components.html(url_copy_html, height=74)

    st.divider()

    render_live_monitor_panel(exam_title, class_name, current_class_roster)

    st.stop()

# =====================================================================
# 📱 學生端：閱卷與寫入函式（多格題按答對格數比例平均計分）
# =====================================================================
def grade_and_submit(reason="正常交卷"):
    if st.session_state.stage == "submitted":
        return
    
    questions = st.session_state.shuffled_questions
    total_earned_points = 0.0
    teacher_wrong_list = []
    student_wrong_nums = []
    review_records = []

    for idx, q in enumerate(questions, 1):
        blanks = q["blanks"]
        num_blanks = len(blanks)
        correct_blanks = 0
        user_inputs_disp = []
        expected_disp = []

        for b_idx, valid_ans_list in enumerate(blanks):
            u_ans = st.session_state.get(f"ans_{q['id']}_{b_idx}", "").strip().lower()
            user_inputs_disp.append(u_ans if u_ans else "(未填)")
            expected_disp.append(" / ".join(valid_ans_list))
            if u_ans in valid_ans_list:
                correct_blanks += 1

        if num_blanks > 0:
            q_earned = points_per_q * (correct_blanks / num_blanks)
        else:
            q_earned = 0.0
        total_earned_points += q_earned

        is_full_correct = (correct_blanks == num_blanks and num_blanks > 0)
        is_partial_correct = (0 < correct_blanks < num_blanks)

        if not is_full_correct:
            teacher_wrong_list.append(
                f"Q{q['id']}:{' ; '.join(user_inputs_disp)}→{' ; '.join(expected_disp)}"
            )
            if is_partial_correct:
                student_wrong_nums.append(f"第 {idx} 題（對 {correct_blanks}/{num_blanks} 格）")
            else:
                student_wrong_nums.append(f"第 {idx} 題")

        review_records.append({
            "num": idx,
            "sentence": q["sentence"],
            "user_ans": " ； ".join(user_inputs_disp),
            "correct_ans": " ； ".join(expected_disp),
            "is_correct": is_full_correct,
            "is_partial": is_partial_correct,
            "earned_points": format_num(q_earned),
            "max_points": format_num(points_per_q)
        })

    score = format_num(total_earned_points)
    teacher_wrong_str = " | ".join(teacher_wrong_list) if teacher_wrong_list else "全對"
    student_wrong_str = "、".join(student_wrong_nums) if student_wrong_nums else "無（全對）"
    
    tw_tz = timezone(timedelta(hours=8))
    now_str = datetime.now(tw_tz).strftime("%Y-%m-%d %H:%M:%S")

    final_reason = reason
    if "正常交卷" in reason and st.session_state.get("violation_warnings", 0) > 0:
        final_reason = f"正常交卷（作答期間曾切屏警告 {st.session_state.violation_warnings}/2 次）"

    row_to_save = [
        now_str,
        class_name,
        exam_title,
        st.session_state.student_id,
        st.session_state.student_name,
        score,
        final_reason,
        teacher_wrong_str
    ]

    try:
        save_or_update_result_to_sheet(row_to_save)
    except Exception as e:
        st.error(f"成績寫入失敗，請立刻舉手向老師反映並保留此畫面截圖：{e}")

    st.session_state.final_score = score
    st.session_state.student_wrong_ids = student_wrong_str
    st.session_state.student_review_records = review_records
    st.session_state.submit_reason = final_reason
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
        "1. 作答時**請勿點擊任何彈出通知**；手機考生建議先開啟 **「月亮圖示」勿擾模式**（⚠️ 切勿開啟飛航模式，以免斷網無法交卷）；筆電考生請勿按 `Esc` 鍵。\n"
        "2. 點擊下方開始按鈕後將**直接進入全螢幕作答**，**嚴禁退出全螢幕、切換其他 App／視窗、切換分頁，輸入框亦禁止貼上文字**。\n"
        f"3. 系統偵測離開考試畫面或退出全螢幕超過 **{grace_sec} 秒**，**前 2 次將跳出警告提醒，第 3 次將直接判定違規並強制自動交卷鎖定**！"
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
            st.session_state.violation_warnings = 0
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

# ================= 階段 2：全螢幕作答 ＋ 防切屏（容許 2 次即時懸浮警語、第 3 次交卷） ＋ 防翻譯 ＋ 防貼上/拖曳 =================
elif st.session_state.stage == "exam":
    elapsed = time.time() - st.session_state.start_timestamp
    remaining = max(0, int(time_limit_sec - elapsed))
    if remaining <= 0:
        grade_and_submit(reason="⏰ 時間到自動交卷")
        st.rerun()

    st.subheader(f"✍️ {exam_title}")
    st.info(f"考生：**{st.session_state.student_id} {st.session_state.student_name}** ｜ 每題 **{format_num(points_per_q)} 分**（滿分 {full_score} 分；多格題按格數均分）")

    # 顯示已累積的切屏違規警語（區分第一次警告與第二次警告）
    if st.session_state.violation_warnings == 1:
        st.error("⚠️ 第一次警告：偵測到離開測驗畫面或退出全螢幕！")
    elif st.session_state.violation_warnings == 2:
        st.error("⚠️ 第二次警告：偵測到離開測驗畫面或退出全螢幕！")

    # 隱藏觸發按鈕：前 2 次記錄警告並刷新警語，第 3 次直接強制交卷
    if st.button("VIOLATION_TRIGGER", key="hidden_violation_btn"):
        st.session_state.violation_warnings += 1
        if st.session_state.violation_warnings >= 3:
            grade_and_submit(reason="⚠️ 切屏或退出全螢幕違規強制交卷（累計 3 次）")
            st.rerun()
        else:
            update_in_progress_warning(
                class_name,
                exam_title,
                st.session_state.student_id,
                st.session_state.violation_warnings
            )
            st.rerun()

    grace_ms = int(grace_sec * 1000)
    current_warns = st.session_state.violation_warnings
    anti_cheat_js = f"""
    <div id="timer-box" style="background:#fff3cd; border:1px solid #ffeeba; padding:10px; border-radius:8px; text-align:center; font-family:sans-serif; font-weight:bold; color:#856404; font-size:16px;">
        ⏳ 剩餘作答時間：<span id="countdown">{remaining}</span> 秒
        <span style="margin-left:8px; font-size:13px; color:#721c24;">（切屏警告：{current_warns}/2 次）</span>
        <button id="fs-btn" onclick="ensureFullScreen()" style="display:none; margin-left:10px; padding:4px 10px; font-size:13px; border-radius:5px; border:1px solid #856404; background:#fff; color:#856404; cursor:pointer;">
            ⛶ 恢復全螢幕
        </button>
    </div>
    <script>
    const parentDoc = window.parent.document;
    const parentWin = window.parent;
    const GRACE_MS = {grace_ms};
    const CURRENT_WARNS = {current_warns};

    function getWarningMessage(warnNum) {{
        if (warnNum === 1) {{
            return '⚠️ 第一次警告：偵測到離開測驗畫面或退出全螢幕！';
        }} else if (warnNum === 2) {{
            return '⚠️ 第二次警告：偵測到離開測驗畫面或退出全螢幕！';
        }} else {{
            return '🚨 已累計第 3 次離開測驗畫面違規！正在強制自動交卷...';
        }}
    }}

    // 在最外層螢幕頂端建立固定懸浮紅色警語橫幅（0.1 秒內立即顯示，不受頁面捲動位置影響）
    function showImmediateFloatingAlert(textMsg, showFsRestore) {{
        let bar = parentDoc.getElementById('immediate-cheat-alert-bar');
        if (!bar) {{
            bar = parentDoc.createElement('div');
            bar.id = 'immediate-cheat-alert-bar';
            bar.style.position = 'fixed';
            bar.style.top = '0';
            bar.style.left = '0';
            bar.style.right = '0';
            bar.style.zIndex = '999999';
            bar.style.background = '#dc3545';
            bar.style.color = '#ffffff';
            bar.style.fontFamily = 'sans-serif';
            bar.style.fontWeight = 'bold';
            bar.style.fontSize = '16px';
            bar.style.textAlign = 'center';
            bar.style.padding = '12px 14px';
            bar.style.boxShadow = '0 4px 12px rgba(0,0,0,0.35)';
            parentDoc.body.appendChild(bar);
        }}
        bar.style.display = 'block';
        bar.innerHTML = `<span>${{textMsg}}</span>` + (showFsRestore
            ? `<button id="float-fs-restore-btn" style="margin-left:12px; padding:4px 10px; font-size:13px; font-weight:bold; border-radius:5px; border:1px solid #fff; background:#fff; color:#dc3545; cursor:pointer;">⛶ 恢復全螢幕</button>`
            : '');
        const restoreBtn = parentDoc.getElementById('float-fs-restore-btn');
        if (restoreBtn) {{
            restoreBtn.onclick = function() {{ ensureFullScreen(); }};
        }}
    }}

    function hideImmediateFloatingAlert() {{
        const bar = parentDoc.getElementById('immediate-cheat-alert-bar');
        if (bar) bar.style.display = 'none';
    }}

    // 若已累計 1 或 2 次違規，頁面重新渲染後立即維持對應次數的頂端懸浮警語
    if (CURRENT_WARNS === 1 || CURRENT_WARNS === 2) {{
        const needFs = Boolean(
            (parentDoc.documentElement.requestFullscreen || parentDoc.documentElement.webkitRequestFullscreen) &&
            !(parentDoc.fullscreenElement || parentDoc.webkitFullscreenElement)
        );
        showImmediateFloatingAlert(getWarningMessage(CURRENT_WARNS), needFs);
    }} else {{
        hideImmediateFloatingAlert();
    }}

    // 進入作答頁面時強制捲動至最頂端（涵蓋主視窗與 Streamlit 捲動容器）
    function scrollExamToTop() {{
        try {{
            parentWin.scrollTo(0, 0);
            parentDoc.documentElement.scrollTop = 0;
            parentDoc.body.scrollTop = 0;
            const selectors = [
                '[data-testid="stAppViewContainer"]',
                '[data-testid="stMain"]',
                'section.main',
                '.main'
            ];
            selectors.forEach(sel => {{
                const el = parentDoc.querySelector(sel);
                if (el) el.scrollTop = 0;
            }});
        }} catch (e) {{}}
    }}
    scrollExamToTop();
    setTimeout(scrollExamToTop, 100);
    setTimeout(scrollExamToTop, 350);

    parentDoc.querySelectorAll('button').forEach(b => {{
        const txt = (b.textContent || b.innerText || '').trim();
        if (txt.includes('VIOLATION_TRIGGER')) {{
            const wrap = b.closest('div[data-testid="stButton"]') || b;
            wrap.style.position = 'fixed';
            wrap.style.left = '-9999px';
            wrap.style.opacity = '0';
        }}
    }});

    parentDoc.documentElement.setAttribute('translate', 'no');
    parentDoc.documentElement.classList.add('notranslate');
    if (!parentDoc.querySelector('meta[name="google"]')) {{
        const meta = parentDoc.createElement('meta');
        meta.name = 'google';
        meta.content = 'notranslate';
        parentDoc.head.appendChild(meta);
    }}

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
        parentDoc.addEventListener('paste', function(e) {{
            e.preventDefault();
        }}, {{ passive: false }});
        parentDoc.addEventListener('drop', function(e) {{
            e.preventDefault();
        }}, {{ passive: false }});
        parentDoc.addEventListener('dragover', function(e) {{
            e.preventDefault();
        }}, {{ passive: false }});
    }}

    let wasFullscreen = Boolean(parentDoc.fullscreenElement || parentDoc.webkitFullscreenElement);
    function ensureFullScreen() {{
        const el = parentDoc.documentElement;
        if (el.requestFullscreen) {{
            el.requestFullscreen().then(() => {{
                wasFullscreen = true;
                document.getElementById('fs-btn').style.display = 'none';
                const floatBtn = parentDoc.getElementById('float-fs-restore-btn');
                if (floatBtn) floatBtn.style.display = 'none';
                scrollExamToTop();
            }}).catch(() => {{}});
        }} else if (el.webkitRequestFullscreen) {{
            el.webkitRequestFullscreen();
            wasFullscreen = true;
            document.getElementById('fs-btn').style.display = 'none';
            const floatBtn = parentDoc.getElementById('float-fs-restore-btn');
            if (floatBtn) floatBtn.style.display = 'none';
            scrollExamToTop();
        }}
    }}
    const supportsFs = Boolean(parentDoc.documentElement.requestFullscreen || parentDoc.documentElement.webkitRequestFullscreen);
    if (supportsFs && !wasFullscreen) {{
        document.getElementById('fs-btn').style.display = 'inline-block';
    }}

    function protectInputs() {{
        const inputs = parentDoc.querySelectorAll('input[type="text"]');
        inputs.forEach(inp => {{
            inp.setAttribute('autocomplete', 'off');
            inp.setAttribute('autocorrect', 'off');
            inp.setAttribute('autocapitalize', 'none');
            inp.setAttribute('spellcheck', 'false');
            inp.setAttribute('translate', 'no');
            if (!inp.__noPasteHooked) {{
                inp.__noPasteHooked = true;
                inp.addEventListener('paste', function(e) {{ e.preventDefault(); }}, {{ passive: false }});
                inp.addEventListener('drop', function(e) {{ e.preventDefault(); }}, {{ passive: false }});
            }}
        }});
    }}
    protectInputs();
    setInterval(protectInputs, 1000);

    let leftAt = null;
    let triggeredThisCycle = false;

    function fireViolationEvent() {{
        if (triggeredThisCycle) return;
        triggeredThisCycle = true;
        const nextWarn = CURRENT_WARNS + 1;
        const isNotFs = supportsFs && !(parentDoc.fullscreenElement || parentDoc.webkitFullscreenElement);
        const msg = getWarningMessage(nextWarn);

        if (nextWarn >= 3) {{
            showImmediateFloatingAlert(msg, false);
        }} else {{
            showImmediateFloatingAlert(msg, isNotFs);
        }}

        const banner = document.getElementById('timer-box');
        if (banner) {{
            banner.style.background = '#dc3545';
            banner.style.color = '#ffffff';
            banner.innerText = msg;
        }}

        const buttons = parentDoc.querySelectorAll('button');
        buttons.forEach(b => {{
            const txt = (b.textContent || b.innerText || '').trim();
            if (txt.includes('VIOLATION_TRIGGER')) {{
                b.click();
            }}
        }});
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
                fireViolationEvent();
            }} else {{
                leftAt = null;
            }}
        }}
    }}

    // 每 150ms 高頻偵測，確保退出全螢幕或切屏超過寬限時間時立即觸發警語
    setInterval(function() {{
        const currentlyFs = Boolean(parentDoc.fullscreenElement || parentDoc.webkitFullscreenElement);
        if (parentDoc.hidden || !parentDoc.hasFocus() || (wasFullscreen && !currentlyFs)) {{
            markLeft();
        }} else if (leftAt) {{
            checkReturn();
        }}

        if (leftAt && (Date.now() - leftAt >= GRACE_MS)) {{
            fireViolationEvent();
        }}
    }}, 150);

    parentDoc.addEventListener('visibilitychange', function() {{
        if (parentDoc.hidden) {{
            markLeft();
        }} else {{
            checkReturn();
        }}
    }});

    parentWin.addEventListener('blur', function() {{ markLeft(); }});
    parentWin.addEventListener('pagehide', function() {{ markLeft(); }});
    parentWin.addEventListener('focus', checkReturn);
    parentWin.addEventListener('pageshow', checkReturn);

    parentDoc.addEventListener('fullscreenchange', function() {{
        if (parentDoc.fullscreenElement) {{
            wasFullscreen = true;
            document.getElementById('fs-btn').style.display = 'none';
            const floatBtn = parentDoc.getElementById('float-fs-restore-btn');
            if (floatBtn) floatBtn.style.display = 'none';
            checkReturn();
        }} else if (wasFullscreen) {{
            document.getElementById('fs-btn').style.display = 'inline-block';
            markLeft();
        }}
    }});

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
    components.html(anti_cheat_js, height=66)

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

# ================= 階段 3：交卷鎖定與成績顯示（老師關閉測驗後自動解鎖答題記錄與正解） =================
elif st.session_state.stage == "submitted":
    components.html("""
    <script>
        const floatBar = window.parent.document.getElementById('immediate-cheat-alert-bar');
        if (floatBar) floatBar.style.display = 'none';
        if (window.parent.document.fullscreenElement && window.parent.document.exitFullscreen) {
            window.parent.document.exitFullscreen().catch(() => {});
        }
    </script>
    """, height=0)

    if "違規" in st.session_state.submit_reason:
        st.error(f"🚨 **{st.session_state.submit_reason}**！系統偵測到您於作答期間累計 3 次離開測驗畫面，已強制鎖定並送出成績。")
    else:
        st.success(f"🎉 **{st.session_state.submit_reason}**！成績已自動登錄至老師成績表，現在可以自由使用手機或電腦（請保留此分頁勿關閉，待老師關閉測驗後切回即可查看正解）。")

    st.metric(
        label=f"考生：{st.session_state.student_id} {st.session_state.student_name}（滿分 {full_score} 分）",
        value=f"{st.session_state.final_score} 分"
    )
    st.write(f"**扣分題號（畫面題序）：** {st.session_state.student_wrong_ids}")

    st.divider()

    render_student_post_submit_panel(points_per_q)