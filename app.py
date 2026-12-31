import streamlit as st
import streamlit.components.v1 as components
import pandas as pd
import gspread
from google.oauth2.service_account import Credentials
import random
import re
import time
import io
import base64
from datetime import datetime
import pytz

# ================= 基本設定與版本號 =================
APP_VERSION = "v3.15 (2026-12-31)"

st.set_page_config(
    page_title="大一英文線上測驗系統",
    page_icon="📝",
    layout="centered",
    initial_sidebar_state="collapsed"
)

TZ = pytz.timezone('Asia/Taipei')
DEFAULT_SPREADSHEET_ID = "1dtHgGX83k91_9dB4VS_qa7BoqJyN2ajmzAdDu0uKBiA"
SPREADSHEET_ID = str(st.secrets.get("FRESHMAN_SPREADSHEET_ID", st.secrets.get("SPREADSHEET_ID", DEFAULT_SPREADSHEET_ID))).strip()
MAX_VIOLATIONS = 3   # 允許切出畫面／跳轉／退出全螢幕最大次數
MAX_AUDIO_PLAYS = 1  # 每個聽力大題最多可播放次數（1 = 只能播一次）

st.markdown("""
    <style>
    #MainMenu {visibility: hidden;}
    footer {visibility: hidden;}
    .stDeployButton {display:none;}
    .reading-box {
        background-color: #f8f9fa;
        border-left: 4px solid #4a90e2;
        padding: 14px 16px;
        border-radius: 6px;
        margin-top: 12px;
        margin-bottom: 16px;
        line-height: 1.6;
        white-space: pre-wrap;
    }
    .ver-badge {
        color: #888;
        font-size: 12px;
        text-align: right;
        margin-top: -10px;
        margin-bottom: 8px;
    }
    </style>
""", unsafe_allow_html=True)

# ================= 輔助函式：轉換 Google Drive 音檔與圖片連結 =================
def extract_gdrive_file_id(url: str) -> str:
    url = str(url).strip()
    if not url:
        return ""
    m = re.search(r"/file/d/([a-zA-Z0-9_-]+)", url)
    if m:
        return m.group(1)
    m2 = re.search(r"[?&]id=([a-zA-Z0-9_-]+)", url)
    if m2 and "drive.google.com" in url:
        return m2.group(1)
    return ""

def normalize_gdrive_url(url: str, mode="download") -> str:
    """將 Google Drive 分享連結自動轉為可直接播放/顯示的網址"""
    url = str(url).strip()
    if not url:
        return ""
    file_id = extract_gdrive_file_id(url)
    if file_id:
        if mode == "image":
            return f"https://drive.google.com/thumbnail?id={file_id}&sz=w1000"
        return f"https://drive.google.com/uc?export=download&id={file_id}"
    return url

def is_audio_link(text: str) -> bool:
    t = str(text).strip().lower()
    if not t.startswith("http"):
        return False
    return any(ext in t for ext in [".mp3", ".m4a", ".wav", ".ogg", ".aac"]) or "drive.google.com" in t

@st.cache_data(ttl=3600, show_spinner=False)
def fetch_gdrive_audio_bytes(url: str):
    """透過後端 Service Account 或公開下載抓取音檔 bytes，解決瀏覽器跨網域/Cookie/病毒掃描頁阻擋"""
    url = str(url).strip()
    file_id = extract_gdrive_file_id(url)
    if not file_id:
        return None, "非 Google Drive 連結"

    api_err = ""
    try:
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaIoBaseDownload

        creds_dict = dict(st.secrets["gcp_service_account"])
        scopes = ["https://www.googleapis.com/auth/drive.readonly"]
        creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
        drive_service = build("drive", "v3", credentials=creds, cache_discovery=False)
        request = drive_service.files().get_media(fileId=file_id)
        buf = io.BytesIO()
        downloader = MediaIoBaseDownload(buf, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        data = buf.getvalue()
        if len(data) > 100:
            return data, "OK (Drive API)"
    except Exception as e_api:
        api_err = str(e_api)

    try:
        import requests
        sess = requests.Session()
        dl_url = f"https://drive.google.com/uc?export=download&id={file_id}"
        resp = sess.get(dl_url, timeout=20)
        if "confirm=" in resp.text or "virus scan warning" in resp.text.lower():
            m = re.search(r'confirm=([0-9A-Za-z_-]+)', resp.text)
            if m:
                resp = sess.get(f"https://drive.google.com/uc?export=download&confirm={m.group(1)}&id={file_id}", timeout=20)
        ctype = resp.headers.get("Content-Type", "").lower()
        if resp.status_code == 200 and "text/html" not in ctype and len(resp.content) > 100:
            return resp.content, "OK (Direct)"
        return None, f"Drive API 失敗: {api_err} | HTTP {resp.status_code} ({ctype})"
    except Exception as e_req:
        return None, f"Drive API 失敗: {api_err} | 備援失敗: {e_req}"

def render_sound_test_widget():
    """登入頁專用：內建瀏覽器合成提示音的耳機／音量測試工具（免上傳測試音檔、支援跨頁記憶音量）"""
    html = """
    <div style="
        background:#eef6ff; border:1px solid #b6d4fe; border-radius:10px;
        padding:10px 14px; margin-bottom:4px; box-sizing:border-box;
        display:flex; align-items:center; flex-wrap:wrap; gap:10px;
        font-family:-apple-system,BlinkMacSystemFont,'Microsoft JhengHei',sans-serif;">
        <button id="test-sound-btn" type="button" style="
            background:#0d6efd; color:#fff; border:none; border-radius:8px;
            padding:8px 14px; font-size:14px; font-weight:bold; cursor:pointer;
            white-space:nowrap;">
            🎧 播放測試音效
        </button>
        <div style="display:flex; align-items:center; gap:8px; flex:1; min-width:170px;">
            <span style="font-size:14px; color:#084298; font-weight:bold; white-space:nowrap;">🔊 音量</span>
            <input id="test-vol-slider" type="range" min="0" max="1" step="0.05" value="0.8" style="flex:1; cursor:pointer;">
            <span id="test-vol-val" style="font-size:13px; color:#084298; font-weight:bold; width:38px; text-align:right;">80%</span>
        </div>
        <span id="test-sound-status" style="font-size:12px; color:#495057;">請確認耳機有聲音再開始作答</span>
    </div>
    <script>
    (function() {
        const parentWin = window.parent;
        if (parentWin._examVolume === undefined) parentWin._examVolume = 0.8;

        const btn = document.getElementById("test-sound-btn");
        const slider = document.getElementById("test-vol-slider");
        const valText = document.getElementById("test-vol-val");
        const status = document.getElementById("test-sound-status");

        slider.value = parentWin._examVolume;
        valText.innerText = Math.round(parentWin._examVolume * 100) + "%";

        slider.addEventListener("input", () => {
            const v = parseFloat(slider.value);
            parentWin._examVolume = v;
            valText.innerText = Math.round(v * 100) + "%";
        });

        btn.addEventListener("click", () => {
            try {
                const AudioCtx = window.AudioContext || window.webkitAudioContext;
                const ctx = new AudioCtx();
                const vol = parseFloat(slider.value);
                const now = ctx.currentTime;

                const notes = [523.25, 659.25, 783.99];
                notes.forEach((freq, i) => {
                    const osc = ctx.createOscillator();
                    const gain = ctx.createGain();
                    osc.type = "sine";
                    osc.frequency.setValueAtTime(freq, now + i * 0.22);
                    gain.gain.setValueAtTime(0.001, now + i * 0.22);
                    gain.gain.linearRampToValueAtTime(Math.max(0.001, vol * 0.35), now + i * 0.22 + 0.03);
                    gain.gain.exponentialRampToValueAtTime(0.001, now + i * 0.22 + 0.2);
                    osc.connect(gain);
                    gain.connect(ctx.destination);
                    osc.start(now + i * 0.22);
                    osc.stop(now + i * 0.22 + 0.22);
                });
                status.innerText = "✅ 已播放測試音！若沒聽到請檢查耳機插孔與電腦音量";
                status.style.color = "#198754";
            } catch (e) {
                status.innerText = "⚠️ 瀏覽器無法播放測試音，請檢查裝置音效設定";
                status.style.color = "#b02a37";
            }
        });
    })();
    </script>
    """
    components.html(html, height=130, scrolling=True)

def render_locked_audio_player(audio_url: str, player_id: str, max_plays: int = 1):
    """自訂防作弊聽力播放器（外層持久化版本）：將 Audio 物件掛載於 window.parent，避免頁面 rerun / 跳轉 / 違規視窗打斷播放"""
    audio_bytes, fetch_status = fetch_gdrive_audio_bytes(audio_url)
    if audio_bytes:
        b64_audio = base64.b64encode(audio_bytes).decode("utf-8")
        lower_u = str(audio_url).lower()
        if ".m4a" in lower_u or ".aac" in lower_u:
            mime = "audio/mp4"
        elif ".wav" in lower_u:
            mime = "audio/wav"
        elif ".ogg" in lower_u:
            mime = "audio/ogg"
        else:
            mime = "audio/mpeg"
        audio_src = f"data:{mime};base64,{b64_audio}"
        fallback_note = ""
    else:
        audio_src = normalize_gdrive_url(audio_url, mode="download")
        fallback_note = f"<div style='font-size:12px;color:#b02a37;'>⚠️ 音檔預載提示：{fetch_status}</div>"

    html = f"""
    <div style="
        background:#f0f4f8; border:1px solid #cbd5e1; border-radius:10px;
        padding:10px 14px; margin-bottom:4px; box-sizing:border-box;
        display:flex; flex-direction:column; gap:8px;
        font-family:-apple-system,BlinkMacSystemFont,'Microsoft JhengHei',sans-serif;"
        oncontextmenu="return false;">
        <div style="display:flex; align-items:center; gap:12px; flex-wrap:wrap;">
            <button id="btn-{player_id}" type="button" style="
                background:#0d6efd; color:#fff; border:none; border-radius:8px;
                padding:8px 16px; font-size:14px; font-weight:bold; cursor:pointer;
                white-space:nowrap; min-width:130px;">
                ▶️ 播放音檔
            </button>
            <div style="flex:1; min-width:120px; background:#dee2e6; height:10px; border-radius:5px; overflow:hidden;">
                <div id="bar-{player_id}" style="width:0%; height:100%; background:#0d6efd; transition:width 0.2s linear;"></div>
            </div>
            <span id="info-{player_id}" style="font-size:13px; color:#334155; font-weight:bold; white-space:nowrap;">
                剩餘次數：--/{max_plays}
            </span>
        </div>
        <div style="display:flex; align-items:center; flex-wrap:wrap; gap:8px;">
            <span style="font-size:13px; color:#334155; font-weight:bold; white-space:nowrap;">🔊 音量調整</span>
            <input id="vol-{player_id}" type="range" min="0" max="1" step="0.05" value="0.8" style="flex:1; min-width:120px; max-width:220px; cursor:pointer;">
            <span id="volval-{player_id}" style="font-size:12px; color:#475569; font-weight:bold; width:38px; text-align:right;">80%</span>
        </div>
        {fallback_note}
    </div>
    <script>
    (function() {{
        const parentWin = window.parent;
        if (!parentWin._audioPlayCounts) parentWin._audioPlayCounts = {{}};
        if (!parentWin._audioObjects) parentWin._audioObjects = {{}};
        if (!parentWin._audioPlayingFlags) parentWin._audioPlayingFlags = {{}};
        if (!parentWin._audioFinishedFlags) parentWin._audioFinishedFlags = {{}};
        if (parentWin._examVolume === undefined) parentWin._examVolume = 0.8;

        const pid = "{player_id}";
        const maxPlays = {max_plays};
        const audioSrc = "{audio_src}";

        if (parentWin._audioPlayCounts[pid] === undefined) {{
            parentWin._audioPlayCounts[pid] = 0;
        }}
        if (parentWin._audioPlayingFlags[pid] === undefined) {{
            parentWin._audioPlayingFlags[pid] = false;
        }}
        if (parentWin._audioFinishedFlags[pid] === undefined) {{
            parentWin._audioFinishedFlags[pid] = false;
        }}

        // 掛載並持久化 Audio 物件於外層視窗，防止 iframe 重建打斷音檔
        if (!parentWin._audioObjects[pid]) {{
            const a = new parentWin.Audio(audioSrc);
            a.preload = "auto";
            a.volume = parentWin._examVolume;
            a.addEventListener("ended", () => {{
                parentWin._audioPlayingFlags[pid] = false;
                if (parentWin._audioPlayCounts[pid] >= maxPlays) {{
                    parentWin._audioFinishedFlags[pid] = true;
                }}
            }});
            a.addEventListener("play", () => {{
                parentWin._audioPlayingFlags[pid] = true;
            }});
            parentWin._audioObjects[pid] = a;
        }}

        const aud = parentWin._audioObjects[pid];
        const btn = document.getElementById("btn-" + pid);
        const bar = document.getElementById("bar-" + pid);
        const info = document.getElementById("info-" + pid);
        const volSlider = document.getElementById("vol-" + pid);
        const volVal = document.getElementById("volval-" + pid);

        aud.volume = parentWin._examVolume;
        volSlider.value = parentWin._examVolume;
        volVal.innerText = Math.round(parentWin._examVolume * 100) + "%";

        volSlider.addEventListener("input", () => {{
            const v = parseFloat(volSlider.value);
            parentWin._examVolume = v;
            aud.volume = v;
            volVal.innerText = Math.round(v * 100) + "%";
        }});

        function syncUI() {{
            if (!btn || !bar || !info) return;
            const used = parentWin._audioPlayCounts[pid] || 0;
            const left = Math.max(0, maxPlays - used);
            const isPlaying = !aud.paused && !aud.ended;
            const isFinished = parentWin._audioFinishedFlags[pid] || (left <= 0 && !isPlaying && aud.ended);

            if (isPlaying) {{
                parentWin._audioPlayingFlags[pid] = true;
                btn.disabled = true;
                btn.innerText = "🔊 播放中";
                btn.style.background = "#198754";
                btn.style.cursor = "not-allowed";
                info.innerText = `播放中...（剩餘 ${{left}} 次）`;
                bar.style.background = "#0d6efd";
                if (aud.duration && aud.duration > 0) {{
                    const pct = Math.min(100, (aud.currentTime / aud.duration) * 100);
                    bar.style.width = pct + "%";
                }}
            }} else if (isFinished || left <= 0) {{
                btn.disabled = true;
                btn.innerText = "🚫 已達上限";
                btn.style.background = "#6c757d";
                btn.style.cursor = "not-allowed";
                info.innerText = `剩餘次數：0/${{maxPlays}}`;
                bar.style.width = "100%";
                bar.style.background = "#6c757d";
            }} else {{
                btn.disabled = false;
                btn.innerText = "▶️ 播放音檔";
                btn.style.background = "#0d6efd";
                btn.style.cursor = "pointer";
                info.innerText = `剩餘次數：${{left}}/${{maxPlays}}`;
                bar.style.width = "0%";
                bar.style.background = "#0d6efd";
            }}
        }}

        btn.addEventListener("click", () => {{
            const used = parentWin._audioPlayCounts[pid] || 0;
            if (used >= maxPlays || !aud.paused) return;
            parentWin._audioPlayCounts[pid] = used + 1;
            aud.currentTime = 0;
            aud.volume = parentWin._examVolume;
            aud.play().then(() => {{
                parentWin._audioPlayingFlags[pid] = true;
                syncUI();
            }}).catch((err) => {{
                parentWin._audioPlayCounts[pid] = used;
                btn.innerText = "⚠️ 無法播放";
                btn.disabled = false;
                info.innerText = (err && err.message) ? err.message.slice(0, 30) : "請確認音檔共用權限";
                syncUI();
            }});
        }});

        syncUI();
        // 定時同步外層 Audio 狀態與進度條
        setInterval(syncUI, 250);
    }})();
    </script>
    """
    components.html(html, height=160 if fallback_note else 135, scrolling=True)

# ================= Google Sheets 連線與快取 =================
def get_first_value(row: dict, candidates: list, default=""):
    """依候選欄位名稱依序取值，相容新舊題庫（例如單字測驗、聽力閱讀測驗）"""
    for c in candidates:
        if c in row and str(row[c]).strip() != "":
            return str(row[c]).strip()
    return default
@st.cache_resource
def get_gsheet_client():
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive"
    ]
    creds_dict = dict(st.secrets["gcp_service_account"])
    creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
    return gspread.authorize(creds)

def get_spreadsheet(spreadsheet_id: str = ""):
    target_id = str(spreadsheet_id or SPREADSHEET_ID).strip()
    client = get_gsheet_client()
    return client.open_by_key(target_id)

@st.cache_data(ttl=60)
def list_bank_sheets(spreadsheet_id: str = ""):
    target_id = str(spreadsheet_id or SPREADSHEET_ID).strip()
    sh = get_spreadsheet(target_id)
    titles = [ws.title for ws in sh.worksheets()]
    banks = [t for t in titles if "題庫" in t]
    return banks if banks else ["題庫"]

@st.cache_data(ttl=60)
def list_roster_sheets(spreadsheet_id: str = ""):
    target_id = str(spreadsheet_id or SPREADSHEET_ID).strip()
    sh = get_spreadsheet(target_id)
    titles = [ws.title for ws in sh.worksheets()]
    rosters = [t for t in titles if "名單" in t]
    return rosters if rosters else ["名單_華文一甲"]

@st.cache_data(ttl=60)
def load_sheet_data(worksheet_name, spreadsheet_id: str = ""):
    target_id = str(spreadsheet_id or SPREADSHEET_ID).strip()
    sh = get_spreadsheet(target_id)
    ws = sh.worksheet(worksheet_name)
    return ws.get_all_records()

def normalize_scoring_mode(mode_val: str) -> str:
    s = str(mode_val or "").strip().lower()
    if s in ("custom_pts", "per_question", "custom", "自訂配分", "逐題配分", "配分欄"):
        return "custom_pts"
    return "100_avg"

@st.cache_data(ttl=60)
def load_bank_databases():
    """讀取主資料庫「題庫清單」分頁，回傳 [(顯示名稱, 試算表ID, 計分模式), ...]。"""
    items = []
    try:
        rows = load_sheet_data("題庫清單", SPREADSHEET_ID)
        for r in rows:
            name = str(r.get("顯示名稱", "")).strip()
            sid = str(r.get("試算表ID", "")).strip()
            raw_mode = get_first_value(r, ["計分模式", "配分模式", "ScoringMode"], "100_avg")
            mode = normalize_scoring_mode(raw_mode)
            if name and sid:
                items.append((name, sid, mode))
    except Exception:
        pass
    if not any(sid == SPREADSHEET_ID for _, sid, _ in items):
        items.insert(0, ("主資料庫（預設）", SPREADSHEET_ID, "100_avg"))
    return items

@st.cache_data(ttl=30)
def load_settings():
    rows = load_sheet_data("測驗設定")
    settings = {}
    for r in rows:
        key = str(r.get("設定項目", "")).strip()
        val = str(r.get("設定值", "")).strip()
        if key:
            settings[key] = val
    return settings

def update_setting_in_sheet(updates: dict):
    sh = get_spreadsheet()
    ws = sh.worksheet("測驗設定")
    all_vals = ws.get_all_values()
    key_to_row = {}
    for r_idx, row in enumerate(all_vals, start=1):
        if row and r_idx > 1:
            key_to_row[row[0].strip()] = r_idx

    for k, v in updates.items():
        if k in key_to_row:
            ws.update_cell(key_to_row[k], 2, str(v))
        else:
            ws.append_row([k, str(v)])

def append_row_with_retry(worksheet_name, row_values, max_retries=5):
    time.sleep(random.uniform(0.05, 0.25))
    sh = get_spreadsheet()
    ws = sh.worksheet(worksheet_name)
    for attempt in range(max_retries):
        try:
            ws.append_row(row_values, value_input_option="USER_ENTERED")
            return True
        except Exception as e:
            if attempt == max_retries - 1:
                raise e
            wait_time = (2 ** attempt) + random.uniform(0.5, 1.5)
            time.sleep(wait_time)
    return False

def sync_score_to_grade_sheets(student_id: str, exam_title: str, score: float, max_retries: int = 3):
    """將學生分數直接回填至主資料庫所有以「總成績」開頭的分頁（依 C 欄學號比對，自動補齊 F1 起的測驗欄）。
    重考採「最新覆蓋」原則。回傳 (成功寫入分頁數, 錯誤訊息字串)。
    """
    sid_target = str(student_id or "").strip().upper()
    title_target = str(exam_title or "").strip()
    if not sid_target or not title_target:
        return 0, ""

    updated_count = 0
    errors = []
    for attempt in range(max_retries):
        try:
            ss = get_spreadsheet(SPREADSHEET_ID)
            grade_sheets = [ws for ws in ss.worksheets() if ws.title.startswith("總成績")]
            for ws in grade_sheets:
                vals = ws.get_all_values()
                if len(vals) < 2:
                    continue
                target_row = None
                for r_idx in range(1, len(vals)):
                    row = vals[r_idx]
                    if len(row) >= 3 and str(row[2]).strip().upper() == sid_target:
                        target_row = r_idx + 1
                        break
                if not target_row:
                    continue

                header_row = vals[0] if vals else []
                target_col = None
                for c_idx in range(5, len(header_row)):  # F 欄起 (index 5)
                    if str(header_row[c_idx]).strip() == title_target:
                        target_col = c_idx + 1
                        break
                if not target_col:
                    target_col = max(len(header_row) + 1, 6)
                    ws.update_cell(1, target_col, title_target)

                ws.update_cell(target_row, target_col, score)
                updated_count += 1
            return updated_count, ""
        except Exception as e:
            if attempt == max_retries - 1:
                errors.append(str(e))
                return updated_count, "; ".join(errors)
            time.sleep((2 ** attempt) + random.uniform(0.3, 1.0))
    return updated_count, ""

# ================= 試卷組裝 =================

def build_exam_sections(raw_rows, scoring_mode: str = "100_avg"):
    mode = normalize_scoring_mode(scoring_mode)
    def sort_key(row):
        sec_raw = get_first_value(row, ["大題編號", "大題", "Section", "Part"], "1")
        q_raw = get_first_value(row, ["題號", "編號", "No", "Q"], "0")
        sec_num = int(re.sub(r"\D", "", sec_raw)) if re.search(r"\d", sec_raw) else 999
        q_num = int(re.sub(r"\D", "", q_raw)) if re.search(r"\d", q_raw) else 999
        return (sec_num, sec_raw, q_num, q_raw)

    sorted_rows = sorted(raw_rows, key=sort_key)

    sections_map = {}
    sections_order = []
    global_idx = 0

    for row in sorted_rows:
        sec_id = get_first_value(row, ["大題編號", "大題", "Section", "Part"], "1")
        sec_name = get_first_value(row, ["大題名稱", "大題標題", "類型", "題型"], f"第 {sec_id} 大題")
        sec_key = f"{sec_id}__{sec_name}"

        if sec_key not in sections_map:
            sections_map[sec_key] = {
                "sec_id": sec_id,
                "sec_name": sec_name,
                "audio_url": "",
                "questions": []
            }
            sections_order.append(sec_key)

        shared = get_first_value(row, ["共享內容", "音檔連結", "音檔網址", "文章", "文章內容"], "")
        passage_text = ""
        if shared:
            if is_audio_link(shared):
                if not sections_map[sec_key]["audio_url"]:
                    sections_map[sec_key]["audio_url"] = shared
            else:
                passage_text = shared

        img_url = get_first_value(row, ["圖片網址", "圖片", "圖片連結"], "")

        # 相容多種題目內容欄位名稱（含舊版單字測驗的「句子」欄）
        prompt_text = get_first_value(
            row,
            ["題目內容", "句子", "題目", "題幹", "英文題目", "中文提示", "提示", "問題", "Question", "Prompt"],
            ""
        )
        ans_check = get_first_value(row, ["正解", "答案", "正確答案", "標準答案", "Answer"], "")
        # 跳過異常重複標題列（例如 Unit 10 第 2 列）或空白列
        if not prompt_text and not ans_check:
            continue
        if prompt_text.strip() in ("完整例句（原句＋新增提示句）", "句子", "題目內容") or ans_check.strip() in ("目標單字", "正解"):
            continue

        # 收集選項
        opt_dict = {}
        for letter in ["A", "B", "C", "D"]:
            val = get_first_value(row, [f"選項{letter}", f"Option{letter}", letter], "")
            if val:
                opt_dict[letter] = val

        ans_raw = get_first_value(row, ["正解", "答案", "正確答案", "標準答案", "Answer"], "")
        q_type_raw = get_first_value(row, ["題型", "作答方式", "Type"], "")

        # 自動判斷是否為填空題：明確標記「填空」/「填寫」/「拼寫」，或沒有任何 A/B/C/D 選項
        is_fill = (
            any(k in q_type_raw for k in ["填空", "填寫", "拼字", "拼寫", "簡答", "fill", "FILL", "text"])
            or len(opt_dict) == 0
        )

        if is_fill:
            q_type = "fill"
            options_list = []
            correct_text = ans_raw
        else:
            q_type = "mc"
            ans_letter = ans_raw.upper()
            correct_text = opt_dict.get(ans_letter, "")
            if not correct_text and ans_letter in [v.upper() for v in opt_dict.values()]:
                correct_text = ans_raw

            options_list = list(opt_dict.values())
            # 若選項內容本身就是 A/B/C/D（或 (A)/(B)/(C)/(D)），固定照順序排列不打亂
            normalized_opts = [re.sub(r"[\s()（）\[\].．、]", "", o).upper() for o in options_list]
            if normalized_opts != ["A", "B", "C", "D"][:len(normalized_opts)]:
                random.shuffle(options_list)

        pts_raw = get_first_value(row, ["配分", "分數", "Points"], "")
        try:
            pts = float(pts_raw) if pts_raw else 1.0
        except ValueError:
            pts = 1.0

        sections_map[sec_key]["questions"].append({
            "q_idx": global_idx,
            "q_num": get_first_value(row, ["題號", "編號", "No", "Q"], str(global_idx + 1)),
            "q_type": q_type,
            "prompt": prompt_text,
            "passage": passage_text,
            "image_url": img_url,
            "options": options_list,
            "correct_text": correct_text,
            "points": pts
        })
        global_idx += 1

    sections_list = [sections_map[k] for k in sections_order]
    if mode == "100_avg" and global_idx > 0:
        base_pts = round(100.0 / global_idx, 2)
        allocated = 0.0
        flat_qs = [q for sec in sections_list for q in sec["questions"]]
        for i, q in enumerate(flat_qs):
            if i < len(flat_qs) - 1:
                q["points"] = base_pts
                allocated += base_pts
            else:
                q["points"] = round(100.0 - allocated, 2)
    return sections_list

# ================= Session State 初始化 =================
defaults = {
    "stage": "login",
    "pending_student": None,
    "student_id": "",
    "student_name": "",
    "class_name": "",
    "exam_title": "",
    "exam_sections": [],
    "user_answers": {},
    "start_time": None,
    "duration_min": 60,
    "violations": 0,
    "scoring_mode": "100_avg",
    "submit_reason": "",
    "score": 0,
    "max_score": 0,
    "correct_count": 0,
    "total_q": 0,
    "submitted_records": [],
    "review_open_time": None,
    "is_teacher": False
}
for k, v in defaults.items():
    if k not in st.session_state:
        st.session_state[k] = v

# ================= 批改與交卷核心函式 =================
def grade_and_submit(reason="正常交卷"):
    if st.session_state.stage == "done":
        return

    sections = st.session_state.exam_sections
    answers = st.session_state.user_answers
    total_q = 0
    correct_count = 0
    earned_pts = 0.0
    max_pts = 0.0
    detail_logs = []

    for sec in sections:
        for q in sec["questions"]:
            total_q += 1
            pts = q["points"]
            max_pts += pts
            u_ans = str(answers.get(q["q_idx"], "")).strip()
            c_ans = str(q["correct_text"]).strip()
            if q.get("q_type") == "fill":
                is_right = (u_ans.lower() == c_ans.lower()) and (c_ans != "")
            else:
                is_right = (u_ans == c_ans) and (c_ans != "")
            if is_right:
                correct_count += 1
                earned_pts += pts
            detail_logs.append({
                "大題": sec["sec_name"],
                "題號": q["q_num"],
                "學生作答": u_ans if u_ans else "(未作答)",
                "正確答案": c_ans,
                "得分": f"{pts:g}" if is_right else "0",
                "對錯": "⭕" if is_right else "❌"
            })

    mode = normalize_scoring_mode(st.session_state.get("scoring_mode", "100_avg"))
    if mode == "custom_pts":
        final_score = round(earned_pts, 1)
    elif max_pts > 0:
        final_score = round(earned_pts, 1) if abs(max_pts - 100) < 0.01 else round((earned_pts / max_pts) * 100, 1)
    else:
        final_score = 0

    now_str = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
    row_data = [
        now_str,
        st.session_state.exam_title,
        st.session_state.class_name,
        st.session_state.student_id,
        st.session_state.student_name,
        final_score,
        f"{correct_count}/{total_q}",
        reason,
        st.session_state.violations
    ]
    try:
        append_row_with_retry("成績紀錄", row_data)
    except Exception as e:
        st.error(f"成績寫入雲端時發生暫時性錯誤，請截圖本頁並告知老師：{e}")

    _, sync_err = sync_score_to_grade_sheets(
        st.session_state.student_id,
        st.session_state.exam_title,
        final_score,
    )
    if sync_err:
        st.warning(f"總成績分頁同步提醒（原始紀錄已存於成績紀錄）：{sync_err}")

    st.session_state.score = final_score
    st.session_state.max_score = max_pts
    st.session_state.correct_count = correct_count
    st.session_state.total_q = total_q
    st.session_state.submit_reason = reason
    st.session_state.submitted_records = detail_logs
    st.session_state.stage = "done"

# ================= 交卷後面板 =================
def render_student_post_submit_panel():
    components.html("""
    <script>
    try {
        const parentDoc = window.parent.document;
        const parentWin = window.parent;
        parentDoc.querySelectorAll('#cheat-warning-overlay, #fs-lock-overlay, #fixed-exam-hud').forEach(el => el.remove());
        if (parentWin._examCountdown) clearInterval(parentWin._examCountdown);
        if (parentWin._onVisChange) parentDoc.removeEventListener('visibilitychange', parentWin._onVisChange);
        if (parentWin._onBlur) parentWin.removeEventListener('blur', parentWin._onBlur);
        if (parentWin._onFsChange) {
            parentDoc.removeEventListener('fullscreenchange', parentWin._onFsChange);
            parentDoc.removeEventListener('webkitfullscreenchange', parentWin._onFsChange);
        }
        if (parentWin._onBeforeUnload) parentWin.removeEventListener('beforeunload', parentWin._onBeforeUnload);

        // 交卷或強制交卷後，強制停止並清除所有外層持久化音檔
        if (parentWin._audioObjects) {
            Object.keys(parentWin._audioObjects).forEach(pid => {
                const a = parentWin._audioObjects[pid];
                if (a) {
                    try {
                        a.pause();
                        a.currentTime = 0;
                        a.src = "";
                    } catch (err) {}
                }
            });
            parentWin._audioObjects = {};
        }
        parentWin._audioPlayingFlags = {};
        parentWin._audioFinishedFlags = {};

        // 強化防截圖、防右鍵、防複製與防列印保護
        parentDoc.oncontextmenu = (e) => e.preventDefault();
        parentDoc.oncopy = (e) => e.preventDefault();
        parentDoc.onselectstart = (e) => e.preventDefault();

        if (!parentDoc.getElementById('anti-screenshot-style')) {
            const style = parentDoc.createElement('style');
            style.id = 'anti-screenshot-style';
            style.innerHTML = `
                @media print { body { display: none !important; } }
                body { -webkit-user-select: none; user-select: none; }
            `;
            parentDoc.head.appendChild(style);
        }

        if (parentWin._onReviewKeyDown) {
            parentDoc.removeEventListener('keydown', parentWin._onReviewKeyDown);
        }
        parentWin._onReviewKeyDown = (e) => {
            if (e.key === 'PrintScreen' || (e.ctrlKey && e.key.toLowerCase() === 'p') || (e.ctrlKey && e.key.toLowerCase() === 's')) {
                e.preventDefault();
                try { navigator.clipboard.writeText(''); } catch (err) {}
            }
        };
        parentDoc.addEventListener('keydown', parentWin._onReviewKeyDown);
    } catch (e) {}
    </script>
    """, height=10)

    st.success(f"🎉 已完成交卷！（狀態：{st.session_state.submit_reason}）")
    col1, col2 = st.columns(2)
    with col1:
        if normalize_scoring_mode(st.session_state.get("scoring_mode", "100_avg")) == "custom_pts" and st.session_state.max_score > 0:
            st.metric("測驗得分", f"{st.session_state.score:g} / {st.session_state.max_score:g} 分")
        else:
            st.metric("測驗得分", f"{st.session_state.score:g} 分")
    with col2:
        st.metric("答對題數", f"{st.session_state.correct_count} / {st.session_state.total_q}")

    REVIEW_LIMIT_SEC = 300  # 限時 5 分鐘

    if st.session_state.review_open_time is not None:
        elapsed_rev = (datetime.now(TZ) - st.session_state.review_open_time).total_seconds()
        rem_rev = max(0, int(REVIEW_LIMIT_SEC - elapsed_rev))
        if rem_rev <= 0:
            st.warning("⏰ 檢討答案時間已結束（限時 5 分鐘）。")
        else:
            m_rev, s_rev = divmod(rem_rev, 60)
            st.caption(f"⏳ 檢討答案剩餘時間：**{m_rev}:{s_rev:02d}**")
            st.subheader("📋 作答結果與正確答案")
            df_res = pd.DataFrame(st.session_state.submitted_records)
            st.dataframe(df_res, use_container_width=True, hide_index=True)

            # 倒數結束自動刷新隱藏答案
            components.html(f"""
            <script>
            (function() {{
                const parentWin = window.parent;
                const parentDoc = window.parent.document;
                if (parentWin._reviewCountdownTimer) clearTimeout(parentWin._reviewCountdownTimer);
                parentWin._reviewCountdownTimer = setTimeout(() => {{
                    parentWin.location.reload();
                }}, {rem_rev * 1000});
            }})();
            </script>
            """, height=0)
    else:
        if st.button("🔍 檢查答案", use_container_width=True):
            load_settings.clear()
            cur_settings = load_settings()
            show_ans = cur_settings.get("開放檢討答案", "FALSE").upper() in ("TRUE", "YES", "1", "是")
            if show_ans:
                st.session_state.review_open_time = datetime.now(TZ)
                st.rerun()
            else:
                st.warning("🔒 老師尚未開放檢討答案。")

# ================= 階段 0：老師管理後台 =================
with st.sidebar:
    st.header("👩‍🏫 教師管理區")
    if not st.session_state.is_teacher:
        t_pwd = st.text_input("教師密碼", type="password")
        if st.button("登入後台"):
            expected_pwd = str(st.secrets.get("ADMIN_PASSWORD", "1234")).strip()
            if t_pwd.strip() == expected_pwd:
                st.session_state.is_teacher = True
                st.rerun()
            else:
                st.error("密碼錯誤")
    else:
        st.success("已登入教師模式")
        cur_set = load_settings()

        roster_list = list_roster_sheets(SPREADSHEET_ID)
        cur_roster = cur_set.get("目前名單分頁", roster_list[0])
        roster_idx = roster_list.index(cur_roster) if cur_roster in roster_list else 0

        db_items = load_bank_databases()
        db_ids = [sid for _, sid, _ in db_items]
        db_name_map = {sid: name for name, sid, _ in db_items}
        db_mode_map = {sid: mode for _, sid, mode in db_items}

        cur_db_id = cur_set.get("目前題庫資料庫ID", "").strip() or SPREADSHEET_ID
        if cur_db_id not in db_ids:
            db_items.append((f"自訂分庫 ({cur_db_id[:8]}...)", cur_db_id, "100_avg"))
            db_ids.append(cur_db_id)
            db_name_map[cur_db_id] = f"自訂分庫 ({cur_db_id[:8]}...)"
            db_mode_map[cur_db_id] = "100_avg"

        sel_db_id = st.selectbox(
            "題庫資料庫（分庫切換）",
            db_ids,
            index=db_ids.index(cur_db_id) if cur_db_id in db_ids else 0,
            format_func=lambda sid: db_name_map.get(sid, sid),
            key="teacher_sel_db_id",
        )
        sel_db_mode = db_mode_map.get(sel_db_id, "100_avg")
        st.caption(f"計分模式：{'自訂配分 (custom_pts)' if sel_db_mode == 'custom_pts' else '100 分平均 (100_avg)'}")

        try:
            bank_list = list_bank_sheets(sel_db_id)
        except Exception as e_bank:
            bank_list = ["題庫"]
            st.warning(f"無法讀取所選分庫，請確認已共用給 Service Account：{e_bank}")

        cur_bank = cur_set.get("目前題庫分頁", bank_list[0])
        bank_idx = bank_list.index(cur_bank) if cur_bank in bank_list else 0

        with st.form("teacher_ctrl_form"):
            sel_roster = st.selectbox("切換本次班級名單", roster_list, index=roster_idx)
            sel_bank = st.selectbox("切換本次題庫分頁", bank_list, index=bank_idx)
            sel_title = st.text_input("測驗名稱（寫入成績紀錄用）", value=cur_set.get("測驗名稱", "115-1 期末考"))
            sel_dur = st.number_input("作答時間（分鐘）", min_value=1, max_value=180, value=int(cur_set.get("測驗時間_分鐘", "60")))
            sel_max_attempts = st.number_input("每人最多可考次數（0 = 不限）", min_value=0, max_value=20, value=int(cur_set.get("最多考試次數", "1")))
            sel_open = st.checkbox("開放學生登入作答", value=cur_set.get("開放測驗", "TRUE").upper() in ("TRUE", "YES", "1", "是"))
            sel_review = st.checkbox("開放學生檢討答案", value=cur_set.get("開放檢討答案", "FALSE").upper() in ("TRUE", "YES", "1", "是"))
            save_btn = st.form_submit_button("💾 儲存設定並立即套用", use_container_width=True)

        if save_btn:
            try:
                update_setting_in_sheet({
                    "目前題庫資料庫ID": sel_db_id,
                    "計分模式": sel_db_mode,
                    "目前名單分頁": sel_roster,
                    "目前題庫分頁": sel_bank,
                    "測驗名稱": sel_title.strip() or sel_bank,
                    "測驗時間_分鐘": str(sel_dur),
                    "最多考試次數": str(sel_max_attempts),
                    "開放測驗": "TRUE" if sel_open else "FALSE",
                    "開放檢討答案": "TRUE" if sel_review else "FALSE"
                })
                st.cache_data.clear()
                st.success("✅ 設定已更新！學生端重新整理即可套用。")
                st.rerun()
            except Exception as e:
                st.error(f"儲存失敗：{e}")

        if st.button("🔄 強制清除快取", use_container_width=True):
            st.cache_data.clear()
            st.success("已清除快取！")
        if st.button("登出教師模式", use_container_width=True):
            st.session_state.is_teacher = False
            st.rerun()

        st.divider()
        st.subheader("📥 已繳交名單（最新在最上）")
        if st.button("🔄 重新整理繳交名單", use_container_width=True):
            load_sheet_data.clear()
            st.rerun()
        try:
            rec_rows = load_sheet_data("成績紀錄")
            if rec_rows:
                df_rec = pd.DataFrame(rec_rows)
                cur_exam_name = cur_set.get("測驗名稱", "").strip()
                if cur_exam_name and "測驗名稱" in df_rec.columns:
                    df_rec = df_rec[df_rec["測驗名稱"].astype(str).str.strip() == cur_exam_name]
                # 反向排序：最後繳交的排在最上面
                df_rec = df_rec.iloc[::-1].reset_index(drop=True)
                st.caption(f"目前共有 **{len(df_rec)}** 筆繳交紀錄")
                show_cols = [c for c in ["交卷時間", "時間", "學號", "姓名", "總分", "得分", "分數"] if c in df_rec.columns]
                st.dataframe(df_rec[show_cols] if show_cols else df_rec, use_container_width=True, hide_index=True, height=280)
            else:
                st.caption("目前尚無繳交紀錄。")
        except Exception as e:
            st.caption(f"讀取成績紀錄失敗：{e}")

    st.divider()
    st.caption(f"系統版本：{APP_VERSION}")

# ================= 階段 1：學生登入頁 =================
if st.session_state.stage == "login":
    settings = load_settings()
    exam_open = settings.get("開放測驗", "TRUE").upper() in ("TRUE", "YES", "1", "是")
    exam_title = settings.get("測驗名稱", "大一英文線上測驗")
    bank_db_id = settings.get("目前題庫資料庫ID", "").strip() or SPREADSHEET_ID
    db_mode_lookup = {sid: mode for _, sid, mode in load_bank_databases()}
    scoring_mode = db_mode_lookup.get(bank_db_id) or normalize_scoring_mode(settings.get("計分模式", "100_avg"))
    roster_sheet = settings.get("目前名單分頁", list_roster_sheets(SPREADSHEET_ID)[0])
    try:
        bank_sheet = settings.get("目前題庫分頁", list_bank_sheets(bank_db_id)[0])
    except Exception:
        bank_sheet = settings.get("目前題庫分頁", "題庫")
    duration_min = int(settings.get("測驗時間_分鐘", "60"))

    st.title(f"📝 {exam_title}")
    st.markdown(f'<div class="ver-badge">版本：{APP_VERSION}</div>', unsafe_allow_html=True)

    if not exam_open:
        st.warning("🔒 目前尚未開放測驗，請等候老師宣布開始。")
        st.stop()

    st.caption(f"作答限時：**{duration_min} 分鐘** ｜ 本次測驗若包含聽力播放請先戴上耳機並點擊下方測試音量。")
    render_sound_test_widget()

    if st.session_state.pending_student is None:
        with st.form("login_form"):
            sid_input = st.text_input("請輸入學號（例如 U1321051）").strip().upper()
            submitted = st.form_submit_button("🔍 查詢學號並確認姓名", type="primary", use_container_width=True)

        if submitted:
            if not sid_input:
                st.error("請輸入學號！")
            else:
                try:
                    roster = load_sheet_data(roster_sheet, SPREADSHEET_ID)
                except Exception as e:
                    st.error(f"讀取名單「{roster_sheet}」失敗，請通知老師檢查試算表分頁名稱。({e})")
                    st.stop()

                student_row = next((r for r in roster if str(r.get("學號", "")).strip().upper() == sid_input), None)

                if not student_row:
                    st.error(f"在「{roster_sheet}」中找不到此學號，請確認是否輸入正確或舉手告知老師。")
                else:
                    max_attempts = int(settings.get("最多考試次數", "1"))
                    if max_attempts > 0:
                        try:
                            rec_rows = load_sheet_data("成績紀錄")
                            taken = sum(
                                1 for r in rec_rows
                                if str(r.get("學號", "")).strip().upper() == sid_input
                                and str(r.get("測驗名稱", "")).strip() == exam_title.strip()
                            )
                        except Exception:
                            taken = 0
                        if taken >= max_attempts:
                            st.error(f"⚠️ 您已完成本測驗 **{taken} 次**（上限 {max_attempts} 次），無法再次進入作答。")
                            st.stop()

                    st.session_state.pending_student = {
                        "id": sid_input,
                        "name": str(student_row.get("姓名", "")).strip(),
                        "class_name": str(student_row.get("班級", roster_sheet.replace("名單_", ""))).strip(),
                    }
                    st.rerun()

    else:
        ps = st.session_state.pending_student
        st.info(
            f"### 👤 請確認您的身分\n"
            f"* **班級：** {ps['class_name']}\n"
            f"* **學號：** {ps['id']}\n"
            f"* **姓名：** {ps['name']}"
        )

        if st.button("START_EXAM_TRIGGER", key="hidden_start_btn"):
            try:
                raw_rows = load_sheet_data(bank_sheet, bank_db_id)
            except Exception as e:
                st.error(f"讀取題庫「{bank_sheet}」失敗，請通知老師檢查試算表分頁名稱。({e})")
                st.stop()

            if not raw_rows:
                st.error(f"題庫「{bank_sheet}」內沒有題目，請通知老師。")
            else:
                sections = build_exam_sections(raw_rows, scoring_mode=scoring_mode)
                st.session_state.student_id = ps["id"]
                st.session_state.student_name = ps["name"]
                st.session_state.class_name = ps["class_name"]
                st.session_state.exam_title = exam_title
                st.session_state.scoring_mode = scoring_mode
                st.session_state.exam_sections = sections
                st.session_state.user_answers = {}
                st.session_state.start_time = datetime.now(TZ)
                st.session_state.duration_min = duration_min
                st.session_state.violations = 0
                st.session_state.pending_student = None
                st.session_state.stage = "quiz"
                st.rerun()

        col1, col2 = st.columns(2)
        with col1:
            start_fs_html = """
            <div style="margin:0; padding:0;">
                <button id="confirm-fs-start-btn" type="button" style="
                    width:100%; background:#ff4b4b; color:#fff; border:none;
                    padding:10px 14px; border-radius:8px; font-size:16px;
                    font-weight:bold; cursor:pointer; line-height:1.4;">
                    ✅ 確認是我本人，進入全螢幕開始
                </button>
            </div>
            <script>
            const parentDoc = window.parent.document;

            function hideStartTrigger() {
                const buttons = parentDoc.querySelectorAll('button');
                buttons.forEach(b => {
                    const txt = (b.innerText || b.textContent || '').trim();
                    if (txt.includes('START_EXAM_TRIGGER')) {
                        const wrap = b.closest('div[data-testid="stButton"]') || b;
                        wrap.style.position = 'fixed';
                        wrap.style.left = '-9999px';
                        wrap.style.opacity = '0';
                        wrap.style.pointerEvents = 'none';
                    }
                });
            }
            hideStartTrigger();
            setInterval(hideStartTrigger, 300);

            const btn = document.getElementById('confirm-fs-start-btn');
            btn.addEventListener('click', () => {
                const docEl = parentDoc.documentElement;
                try {
                    if (!parentDoc.fullscreenElement && !parentDoc.webkitFullscreenElement) {
                        const req = docEl.requestFullscreen || docEl.webkitRequestFullscreen || docEl.mozRequestFullScreen || docEl.msRequestFullscreen;
                        if (req) {
                            const p = req.call(docEl);
                            if (p && p.catch) p.catch(() => {});
                        }
                    }
                } catch (err) {}
                btn.disabled = true;
                btn.innerText = '正在進入考場...';
                setTimeout(() => {
                    const buttons = parentDoc.querySelectorAll('button');
                    buttons.forEach(b => {
                        const txt = (b.innerText || b.textContent || '').trim();
                        if (txt.includes('START_EXAM_TRIGGER')) b.click();
                    });
                }, 150);
            });
            </script>
            """
            components.html(start_fs_html, height=52)
        with col2:
            if st.button("↩️ 不是我，重新輸入", use_container_width=True):
                st.session_state.pending_student = None
                st.rerun()

# ================= 階段 2：學生作答頁 =================
elif st.session_state.stage == "quiz":
    st.title(f"📝 {st.session_state.exam_title}")
    st.markdown(f'<div class="ver-badge">版本：{APP_VERSION}</div>', unsafe_allow_html=True)
    st.caption(f"考生：**{st.session_state.student_name} ({st.session_state.student_id})** — {st.session_state.class_name}")

    elapsed = (datetime.now(TZ) - st.session_state.start_time).total_seconds()
    remaining_sec = max(0, int(st.session_state.duration_min * 60 - elapsed))

    if st.button("VIOLATION_TRIGGER", key="hidden_violation_btn"):
        st.session_state.violations += 1
        if st.session_state.violations >= MAX_VIOLATIONS:
            grade_and_submit(reason=f"⚠️ 切出畫面/退出全螢幕達 {MAX_VIOLATIONS} 次強制交卷")
            st.rerun()

    if st.button("TIMEUP_TRIGGER", key="hidden_timeup_btn"):
        grade_and_submit(reason="⏰ 時間到自動交卷")
        st.rerun()

    if st.session_state.violations > 0:
        st.error(f"⚠️ 目前已累計違規：{st.session_state.violations} / {MAX_VIOLATIONS} 次（滿 {MAX_VIOLATIONS} 次將自動強制交卷）")

    anti_cheat_js = f"""
    <script>
    const parentDoc = window.parent.document;
    const parentWin = window.parent;
    const maxV = {MAX_VIOLATIONS};

    parentDoc.querySelectorAll('#cheat-warning-overlay').forEach(el => el.remove());
    parentWin._currentViolations = {st.session_state.violations};

    function clickHiddenButton(keyword) {{
        const buttons = parentDoc.querySelectorAll('button');
        buttons.forEach(b => {{
            const txt = (b.innerText || b.textContent || '').trim();
            if (txt.includes(keyword)) b.click();
        }});
    }}

    function hideTriggerButtons() {{
        const buttons = parentDoc.querySelectorAll('button');
        buttons.forEach(b => {{
            const txt = (b.innerText || b.textContent || '').trim();
            if (txt.includes('VIOLATION_TRIGGER') || txt.includes('TIMEUP_TRIGGER')) {{
                const wrap = b.closest('div[data-testid="stButton"]') || b;
                wrap.style.position = 'fixed';
                wrap.style.left = '-9999px';
                wrap.style.opacity = '1';
                wrap.style.pointerEvents = 'auto';
            }}
        }});
    }}
    hideTriggerButtons();
    setInterval(hideTriggerButtons, 800);

    parentWin._stopAllExamAudio = function() {{
        try {{
            if (parentWin._audioObjects) {{
                Object.keys(parentWin._audioObjects).forEach(pid => {{
                    const a = parentWin._audioObjects[pid];
                    if (a) {{
                        try {{
                            a.pause();
                            a.currentTime = 0;
                            a.src = "";
                            if (a.load) a.load();
                        }} catch (err) {{}}
                    }}
                }});
                parentWin._audioObjects = {{}};
            }}
            parentWin._audioPlayingFlags = {{}};
            parentWin._audioFinishedFlags = {{}};
        }} catch (err) {{}}
    }};

    parentWin._enterExamFullscreen = function() {{
        parentWin._lastViolationTime = Date.now() + 3000;
        const docEl = parentDoc.documentElement;
        try {{
            if (!parentDoc.fullscreenElement && !parentDoc.webkitFullscreenElement) {{
                const req = docEl.requestFullscreen || docEl.webkitRequestFullscreen || docEl.mozRequestFullScreen || docEl.msRequestFullscreen;
                if (req) {{
                    const p = req.call(docEl);
                    if (p && p.catch) p.catch(() => {{}});
                }}
            }}
        }} catch (err) {{}}
    }};

    let hud = parentDoc.getElementById('fixed-exam-hud');
    if (!hud) {{
        hud = parentDoc.createElement('div');
        hud.id = 'fixed-exam-hud';
        hud.style.cssText = `
            position: fixed;
            top: 56px;
            right: 16px;
            z-index: 999998;
            background: #fff3cd;
            border: 2px solid #ffe69c;
            border-radius: 10px;
            padding: 8px 14px;
            box-shadow: 0 4px 14px rgba(0,0,0,0.2);
            display: flex;
            align-items: center;
            gap: 10px;
            font-family: -apple-system, BlinkMacSystemFont, 'Microsoft JhengHei', sans-serif;
        `;
        hud.innerHTML = `
            <span id="hud-timer-text" style="font-size:16px; font-weight:bold; color:#664d03; white-space:nowrap;">⏳ 計算中...</span>
            <span id="hud-violation-badge" style="
                font-size:14px; font-weight:bold; padding:4px 10px;
                border-radius:6px; white-space:nowrap;">
                違規 0/${{maxV}}
            </span>
            <button id="hud-fs-btn" type="button" style="
                background:#0d6efd; color:#fff; border:none;
                padding:6px 12px; border-radius:6px; font-size:14px;
                font-weight:bold; cursor:pointer; white-space:nowrap;">
                🖥️ 回到全螢幕
            </button>
        `;
        parentDoc.body.appendChild(hud);
    }}

    const hudTimerText = parentDoc.getElementById('hud-timer-text');
    const hudViolationBadge = parentDoc.getElementById('hud-violation-badge');
    const hudFsBtn = parentDoc.getElementById('hud-fs-btn');

    function updateHudViolationBadge() {{
        if (!hudViolationBadge) return;
        const c = parentWin._currentViolations || 0;
        if (c > 0) {{
            hudViolationBadge.innerText = `⚠️ 違規 ${{c}}/${{maxV}}`;
            hudViolationBadge.style.background = '#dc3545';
            hudViolationBadge.style.color = '#ffffff';
        }} else {{
            hudViolationBadge.innerText = `違規 0/${{maxV}}`;
            hudViolationBadge.style.background = '#e9ecef';
            hudViolationBadge.style.color = '#495057';
        }}
    }}
    updateHudViolationBadge();

    function updateHudFsBtn() {{
        if (!hudFsBtn) return;
        if (parentDoc.fullscreenElement || parentDoc.webkitFullscreenElement) {{
            hudFsBtn.innerText = '✅ 全螢幕中';
            hudFsBtn.style.background = '#198754';
        }} else {{
            hudFsBtn.innerText = '🖥️ 回到全螢幕';
            hudFsBtn.style.background = '#0d6efd';
        }}
    }}
    if (hudFsBtn) {{
        hudFsBtn.onclick = () => {{
            parentWin._enterExamFullscreen();
            setTimeout(updateHudFsBtn, 300);
        }};
    }}
    updateHudFsBtn();

    if (parentWin._examCountdown) clearInterval(parentWin._examCountdown);
    let remaining = {remaining_sec};
    function renderTimer() {{
        if (!hudTimerText || !hud) return;
        const m = Math.floor(remaining / 60);
        const s = remaining % 60;
        hudTimerText.innerText = `⏳ ${{m}}:${{s < 10 ? '0' : ''}}${{s}}`;
        if (remaining <= 60) {{
            hud.style.background = '#f8d7da';
            hud.style.borderColor = '#f5c2c7';
            hudTimerText.style.color = '#842029';
        }} else {{
            hud.style.background = '#fff3cd';
            hud.style.borderColor = '#ffe69c';
            hudTimerText.style.color = '#664d03';
        }}
    }}
    renderTimer();
    parentWin._examCountdown = setInterval(() => {{
        remaining -= 1;
        if (remaining <= 0) {{
            clearInterval(parentWin._examCountdown);
            if (hudTimerText) hudTimerText.innerText = '⏰ 時間到！交卷中...';
            clickHiddenButton('TIMEUP_TRIGGER');
            return;
        }}
        renderTimer();
    }}, 1000);

    parentWin._showViolationLock = function(count) {{
        if (parentDoc.getElementById('fs-lock-overlay')) return;
        updateHudViolationBadge();

        const isFinal = (count >= maxV);
        const overlay = parentDoc.createElement('div');
        overlay.id = 'fs-lock-overlay';
        overlay.style.cssText = `
            position: fixed;
            inset: 0;
            z-index: 2147483647;
            background: rgba(0, 0, 0, 0.85);
            display: flex;
            align-items: center;
            justify-content: center;
            font-family: -apple-system, BlinkMacSystemFont, 'Microsoft JhengHei', sans-serif;
        `;

        overlay.innerHTML = `
            <div style="
                background: #ffffff;
                border-radius: 14px;
                padding: 28px 32px;
                max-width: 440px;
                width: 90%;
                text-align: center;
                box-shadow: 0 10px 30px rgba(0,0,0,0.4);">
                <div style="font-size: 40px; margin-bottom: 10px;">⚠️</div>
                <h2 style="margin: 0 0 12px 0; color: #b02a37; font-size: 22px;">
                    偵測到切出畫面／退出全螢幕！
                </h2>
                <p style="margin: 0 0 20px 0; color: #333; font-size: 16px; line-height: 1.6;">
                    目前累計違規：<strong>${{count}} / ${{maxV}} 次</strong><br>
                    ${{isFinal ? '<span style="color:#b02a37;font-weight:bold;">已達上限，系統將自動強制交卷！</span>' : `滿 ${{maxV}} 次系統將自動強制交卷。`}}
                </p>
                <button id="fs-lock-confirm-btn" type="button" style="
                    width: 100%;
                    background: ${{isFinal ? '#dc3545' : '#0d6efd'}};
                    color: #ffffff;
                    border: none;
                    padding: 12px 18px;
                    border-radius: 8px;
                    font-size: 17px;
                    font-weight: bold;
                    cursor: pointer;">
                    ${{isFinal ? '確定並查看成績' : '✅ 確定並自動回到全螢幕'}}
                </button>
            </div>
        `;
        parentDoc.body.appendChild(overlay);

        const confirmBtn = parentDoc.getElementById('fs-lock-confirm-btn');
        let clickingLock = false;
        confirmBtn.onclick = () => {{
            if (clickingLock) return;
            clickingLock = true;

            // 1. 立即設定 5 秒冷卻期，避免重新進入全螢幕瞬間再次誤觸違規
            parentWin._lastViolationTime = Date.now() + 1500;

            // 2. 若已達上限，立刻停音檔、清 HUD 與遮罩，避免畫面卡住
            if (isFinal) {{
                try {{ parentWin._stopAllExamAudio(); }} catch (err) {{}}
                try {{
                    parentDoc.querySelectorAll('#fs-lock-overlay, #cheat-warning-overlay, #fixed-exam-hud').forEach(el => el.remove());
                }} catch (err) {{}}
            }} else {{
                try {{
                    parentDoc.querySelectorAll('#fs-lock-overlay').forEach(el => el.remove());
                }} catch (err) {{}}
            }}

            // 3. 若非最後一次違規，非同步嘗試回到全螢幕（失敗也不阻塞）
            if (!isFinal) {{
                setTimeout(() => {{
                    try {{
                        const docEl = parentDoc.documentElement;
                        if (!parentDoc.fullscreenElement && !parentDoc.webkitFullscreenElement) {{
                            const req = docEl.requestFullscreen || docEl.webkitRequestFullscreen || docEl.mozRequestFullScreen || docEl.msRequestFullscreen;
                            if (req) {{
                                const p = req.call(docEl);
                                if (p && p.catch) p.catch(() => {{}});
                            }}
                        }}
                    }} catch (err) {{}}
                    updateHudFsBtn();
                }}, 50);
            }}

            // 4. 觸發隱藏的 VIOLATION_TRIGGER 按鈕，重試最多 3 次
            let tries = 0;
            function triggerWithRetry() {{
                tries += 1;
                try {{
                    const buttons = Array.from(parentDoc.querySelectorAll('button'));
                    const target = buttons.find(b => ((b.innerText || b.textContent || '').trim()).includes('VIOLATION_TRIGGER'));
                    if (target) {{
                        target.disabled = false;
                        target.dispatchEvent(new MouseEvent('click', {{ bubbles: true, cancelable: true }})); target.click();
                        return;
                    }}
                }} catch (err) {{}}
                if (tries < 3) {{
                    setTimeout(triggerWithRetry, 250);
                }}
            }}
            setTimeout(triggerWithRetry, 100);
            if (isFinal) {{
                setTimeout(() => {{
                    try {{
                        if (parentDoc.getElementById('fixed-exam-hud') || parentDoc.getElementById('fs-lock-overlay')) {{
                            parentWin.location.reload();
                        }}
                    }} catch (err) {{}}
                }}, 4000);
            }}
        }};
    }};

    parentWin._reportViolation = function() {{
        if (parentDoc.getElementById('fs-lock-overlay')) return;
        const now = Date.now();
        // 僅防同一瞬間 blur / visibilitychange / fullscreenchange 連發（1200ms），避免擋住後續違規
        if (parentWin._lastViolationTime && (now < parentWin._lastViolationTime)) return;
        parentWin._lastViolationTime = now + 1200;

        // 以伺服器同步的違規次數為基準遞增
        const baseCount = Math.max(parentWin._currentViolations || 0, {st.session_state.violations});
        const nextCount = baseCount + 1;
        parentWin._currentViolations = nextCount;
        parentWin._showViolationLock(nextCount);

        // 若已達上限，立即停止音檔並同步觸發後端強制交卷
        if (nextCount >= maxV) {{
            try {{ parentWin._stopAllExamAudio(); }} catch (err) {{}}
            if (parentWin._examCountdown) clearInterval(parentWin._examCountdown);
            if (parentWin._onVisChange) parentDoc.removeEventListener('visibilitychange', parentWin._onVisChange);
            if (parentWin._onBlur) parentWin.removeEventListener('blur', parentWin._onBlur);
            if (parentWin._onFsChange) {{
                parentDoc.removeEventListener('fullscreenchange', parentWin._onFsChange);
                parentDoc.removeEventListener('webkitfullscreenchange', parentWin._onFsChange);
            }}
            setTimeout(() => {{
                const buttons = Array.from(parentDoc.querySelectorAll('button'));
                const target = buttons.find(b => ((b.innerText || b.textContent || '').trim()).includes('VIOLATION_TRIGGER'));
                if (target) {{
                    target.disabled = false;
                    target.dispatchEvent(new MouseEvent('click', {{ bubbles: true, cancelable: true }}));
                    target.click();
                }}
            }}, 150);
        }}
    }};

    if (parentWin._onVisChange) parentDoc.removeEventListener('visibilitychange', parentWin._onVisChange);
    if (parentWin._onBlur) parentWin.removeEventListener('blur', parentWin._onBlur);
    if (parentWin._onFsChange) {{
        parentDoc.removeEventListener('fullscreenchange', parentWin._onFsChange);
        parentDoc.removeEventListener('webkitfullscreenchange', parentWin._onFsChange);
    }}
    if (parentWin._onBeforeUnload) parentWin.removeEventListener('beforeunload', parentWin._onBeforeUnload);

    parentWin._onVisChange = () => {{ if (parentDoc.hidden) parentWin._reportViolation(); }};
    parentWin._onBlur = () => {{
        // 避免點擊警示視窗本身或瀏覽器焦點短暫抖動誤判
        if (parentDoc.hasFocus && parentDoc.hasFocus()) return;
        parentWin._reportViolation();
    }};
    parentWin._onFsChange = () => {{
        updateHudFsBtn();
        if (!parentDoc.fullscreenElement && !parentDoc.webkitFullscreenElement) {{
            // 僅在已進入過全螢幕後退出才計入違規
            if (parentWin._wasFullscreen) {{
                parentWin._reportViolation();
            }}
        }} else {{
            parentWin._wasFullscreen = true;
        }}
    }};
    if (parentDoc.fullscreenElement || parentDoc.webkitFullscreenElement) {{
        parentWin._wasFullscreen = true;
    }}
    parentWin._onBeforeUnload = (e) => {{ e.preventDefault(); e.returnValue = ''; }};

    parentDoc.addEventListener('visibilitychange', parentWin._onVisChange);
    parentWin.addEventListener('blur', parentWin._onBlur);
    parentDoc.addEventListener('fullscreenchange', parentWin._onFsChange);
    parentDoc.addEventListener('webkitfullscreenchange', parentWin._onFsChange);
    parentWin.addEventListener('beforeunload', parentWin._onBeforeUnload);

    parentDoc.oncontextmenu = (e) => e.preventDefault();
    parentDoc.oncopy = (e) => e.preventDefault();
    </script>
    """
    components.html(anti_cheat_js, height=10)

    for sec in st.session_state.exam_sections:
        st.divider()
        st.subheader(f"📌 {sec['sec_name']}")

        if sec.get("audio_url"):
            st.caption(f"🎧 請點擊下方按鈕聆聽音檔（限播 **{MAX_AUDIO_PLAYS} 次**，播放中無法暫停或拉進度條，可隨時調整下方音量）：")
            render_locked_audio_player(sec["audio_url"], player_id=f"sec_{sec['sec_id']}", max_plays=MAX_AUDIO_PLAYS)

        for q in sec["questions"]:
            if q.get("passage"):
                st.markdown(f'<div class="reading-box">{q["passage"]}</div>', unsafe_allow_html=True)

            if q.get("image_url"):
                st.image(normalize_gdrive_url(q["image_url"], mode="image"), use_container_width=True)

            q_label = f"**第 {q['q_num']} 題**"
            if q["prompt"]:
                q_label += f"：{q['prompt']}"
            q_label += f"  `({q['points']:g} 分)`"

            if q.get("q_type") == "fill":
                prev_val = str(st.session_state.user_answers.get(q["q_idx"], ""))
                ans_input = st.text_input(
                    q_label,
                    value=prev_val,
                    placeholder="請輸入答案",
                    key=f"q_{q['q_idx']}"
                )
                st.session_state.user_answers[q["q_idx"]] = ans_input.strip()
            else:
                prev_val = st.session_state.user_answers.get(q["q_idx"], None)
                prev_idx = q["options"].index(prev_val) if prev_val in q["options"] else None

                choice = st.radio(
                    q_label,
                    options=q["options"],
                    index=prev_idx,
                    key=f"q_{q['q_idx']}"
                )
                st.session_state.user_answers[q["q_idx"]] = choice if choice is not None else ""

    st.divider()

    total_questions = sum(len(s["questions"]) for s in st.session_state.exam_sections)
    answered_count = sum(1 for v in st.session_state.user_answers.values() if str(v).strip() != "")
    if answered_count < total_questions:
        st.caption(f"💡 作答進度：{answered_count} / {total_questions} 題（尚有 **{total_questions - answered_count}** 題未作答）")
    else:
        st.caption(f"✅ 作答進度：{answered_count} / {total_questions} 題（已全部作答完畢）")

    # 僅針對選擇題（q_type == "mc"）檢查未作答題號
    missing_mc = [
        str(q["q_num"])
        for sec in st.session_state.exam_sections
        for q in sec["questions"]
        if q.get("q_type") == "mc" and str(st.session_state.user_answers.get(q["q_idx"], "")).strip() == ""
    ]

    if missing_mc:
        st.warning(f"⚠️ 尚有 **{len(missing_mc)}** 題選擇題未作答：第 **{', '.join(missing_mc)}** 題")
        confirm_missing = st.checkbox(
            "☑️ 我已知悉仍有未作答的選擇題，仍要直接交卷",
            key="confirm_missing_mc_chk"
        )
    else:
        confirm_missing = True

    confirm_submit = st.checkbox(
        "☑️ 我已檢查所有答案，確認要送出試卷（交卷後無法修改）",
        key="confirm_submit_chk"
    )
    if st.button(
        "✅ 確認交卷（送出後無法修改）",
        type="primary",
        use_container_width=True,
        disabled=not (confirm_submit and confirm_missing)
    ):
        grade_and_submit(reason="正常交卷")
        st.rerun()

# ================= 階段 3：交卷完成頁 =================
elif st.session_state.stage == "done":
    render_student_post_submit_panel()
