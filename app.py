# -*- coding: utf-8 -*-
"""
永寬化學股份有限公司
ISO 50001 重大能源使用設備 (SEUs) 網頁版管理系統
v2.1 - 修正圓餅圖空值錯誤、強化資料讀取穩定性
"""
import streamlit as st
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import base64, json, os, math, glob, re, hashlib
import html as _html
from io import BytesIO
from PIL import Image
from datetime import datetime

# ─────────────────────────────────────────────────────────────────────────────
# Helper: 照片壓縮
#   目的：使用者手機拍照隨便就是 3~8MB 一張，335 台設備 x 2 張(外觀+銘牌)
#   累積起來很快就會撞到 Streamlit Cloud 的記憶體上限（約 1GB）跟 Supabase
#   免費方案的 1GB 儲存空間。統一在「存進資料庫之前」做兩件事：
#     1. 縮小尺寸：長邊超過 MAX_DIM 就等比例縮小（現場設備照片不需要原始解析度）
#     2. 轉成 JPEG 並壓縮品質：PNG/HEIC 等格式統一轉為 JPEG，去除不需要的透明度、
#        大幅縮小檔案體積
# ─────────────────────────────────────────────────────────────────────────────
PHOTO_MAX_DIM = 1600   # 長邊像素上限，一般設備現場照片這個解析度已經很夠看
PHOTO_QUALITY = 82     # JPEG 壓縮品質（1~95），82 是畫質與檔案大小的合理平衡點

def compress_photo_bytes(raw_bytes, max_dim=PHOTO_MAX_DIM, quality=PHOTO_QUALITY):
    """把任意圖片位元組壓縮成較小的 JPEG 位元組。
    輸入格式失敗時（例如檔案損毀），直接回傳原始位元組，不讓壓縮失敗擋住整個上傳流程。"""
    try:
        img = Image.open(BytesIO(raw_bytes))
        img = img.convert("RGB")   # 去除透明度／調色盤，JPEG 不支援透明通道
        w, h = img.size
        longest = max(w, h)
        if longest > max_dim:
            scale = max_dim / longest
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue()
    except Exception:
        return raw_bytes

@st.cache_data(show_spinner=False, max_entries=300)
def _photo_display_bytes(b64_str, rot=0, max_dim=900):
    """把資料庫裡的原始照片（base64，長邊最多 1600px）轉成「顯示用」的小圖 JPEG 位元組。
    為什麼要這樣做：st.image 收到 PIL 圖片物件時，每次重新整理都會再縮圖、再編碼一次；
    而且原圖比畫面上顯示的大很多，傳到瀏覽器也慢。這裡改成：
      1. 解碼時就讓 JPEG 直接縮小（draft 模式，比完整解碼快很多）
      2. 長邊限制在 max_dim（視窗裡一張圖最寬也只有幾百 px）
      3. 結果快取：同一張照片（同一個旋轉角度）第二次起直接讀快取，不再解碼
    st.image 收到現成的 JPEG 位元組、寬度又夠小時，會原封不動送出，不再重新編碼。"""
    raw = base64.b64decode(b64_str)
    img = Image.open(BytesIO(raw))
    try:
        img.draft("RGB", (max_dim, max_dim))
    except Exception:
        pass
    img = img.convert("RGB")
    if rot:
        img = img.rotate(-rot, expand=True)
    if max(img.size) > max_dim:
        img.thumbnail((max_dim, max_dim), Image.LANCZOS)
    out = BytesIO()
    img.save(out, format="JPEG", quality=82)
    return out.getvalue()

def compress_photo_to_b64(uploaded_file, max_dim=PHOTO_MAX_DIM, quality=PHOTO_QUALITY):
    """接收 st.file_uploader 回傳的檔案物件，壓縮後回傳 (base64字串, 原始KB, 壓縮後KB)"""
    raw_bytes = uploaded_file.read()
    original_kb = len(raw_bytes) / 1024
    compressed_bytes = compress_photo_bytes(raw_bytes, max_dim, quality)
    compressed_kb = len(compressed_bytes) / 1024
    return base64.b64encode(compressed_bytes).decode(), original_kb, compressed_kb

# ─────────────────────────────────────────────────────────────────────────────
# Helper: 置中表格
# ─────────────────────────────────────────────────────────────────────────────
def centered_table(df, context="default", max_height=None):
    """將 DataFrame 轉為可自訂字體與對齊的 HTML 表格
    context: dash / equip / score / energy / load / default
    max_height: 選填，設定後表格會限制在這個高度（px）內，超過的部分改成
                表格內部上下捲動，不會把整個頁面往下撐得很長；表頭會固定在
                捲動區塊最上方，捲動時仍看得到欄位名稱。
    """
    fmt = st.session_state.get("fmt", {})
    ff  = fmt.get("font_family", "Noto Sans TC")
    key_size  = f"{context}_table_size"
    key_align = f"{context}_table_align"
    fs    = fmt.get(key_size,  st.session_state.get("font_size", 14))
    align = fmt.get(key_align, st.session_state.get("table_align", "center"))
    styles = f"""
    <style>
    .ctable {{ width:100%; border-collapse:collapse; font-size:{fs}px;
               margin-bottom:8px; font-family:'{ff}',sans-serif; }}
    .ctable th {{
        background:#1a3a5c; color:#fff; padding:9px 12px;
        text-align:center; font-weight:700; border:1px solid #334155;
        font-size:{fs}px; font-family:'{ff}',sans-serif;
    }}
    .ctable td {{
        padding:8px 12px; text-align:{align};
        border:1px solid #e2e8f0; color:#1e293b;
        font-size:{fs}px; font-family:'{ff}',sans-serif;
    }}
    .ctable tr:nth-child(even) td {{ background:#f8fafc; }}
    .ctable tr:hover td {{ background:#eff6ff; }}
    </style>
    """
    rows_html = ""
    def _cell(v):
        # 儲存格文字若含換行或空白行（Excel 儲存格常見），Markdown 會把 HTML 區塊在那裡截斷，
        # 後半張表就變成原始碼文字。這裡把所有空白與換行壓成單一空格再放進表格。
        return re.sub(r"\s+", " ", v).strip() if isinstance(v, str) else v
    for _, row in df.iterrows():
        cells = "".join(f"<td>{_cell(v)}</td>" for v in row.values)
        rows_html += f"<tr>{cells}</tr>"
    headers = "".join(f"<th>{col}</th>" for col in df.columns)
    table_html = f"""<table class="ctable"><thead><tr>{headers}</tr></thead><tbody>{rows_html}</tbody></table>"""
    if max_height:
        wrap_style = f"max-height:{max_height}px; overflow-y:auto; border:1px solid #e2e8f0; border-radius:6px;"
        sticky_css = "<style>.ctable-scroll .ctable th { position: sticky; top: 0; z-index: 1; }</style>"
        html = f"""{styles}{sticky_css}<div class="ctable-scroll" style="{wrap_style}">{table_html}</div>"""
    else:
        html = f"""{styles}{table_html}"""
    st.markdown(html, unsafe_allow_html=True)

# ─────────────────────────────────────────────────────────────────────────────
# 0. 頁面設定
# ─────────────────────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="永寬化學 ISO 50001",
    layout="wide",
    initial_sidebar_state="expanded",
    page_icon="⚡"
)

st.markdown("""
<style>
  [data-testid="stSidebar"] { background:#1a3a5c !important; }
  [data-testid="stSidebar"] * { color:#e2e8f0 !important; }
  /* v3.10（W1）：上一行把側邊欄所有文字染成淺灰（深藍底才看得清楚），連白色輸入框裡的密碼點點也變淺灰、
     不好辨識。輸入框裡的文字（含按「👁」顯示的明碼）改回黑色；標題、說明、按鈕不受影響 */
  [data-testid="stSidebar"] input { color:#111827 !important; -webkit-text-fill-color:#111827 !important; caret-color:#111827; }
  [data-testid="stSidebar"] .stButton button {
    background:#2563a8; color:#fff; border-radius:8px; border:none; width:100%;
  }
  /* 「永寬能源管理系統」連結按鈕：白底深藍字。上面 [data-testid="stSidebar"] * 會把側邊欄
     所有文字強制染成淺灰（!important），所以這裡用專屬 key 的選擇器（優先權較高）蓋回去 */
  .st-key-energy_link_box a { background:#ffffff !important; border:none !important; border-radius:8px; }
  .st-key-energy_link_box a:hover { background:#e2e8f0 !important; }
  .st-key-energy_link_box a, .st-key-energy_link_box a * { color:#1a3a5c !important; font-weight:500; }
  /* 詳情視窗右上角的關閉鈕：紅色圓鈕、白色粗 X、加大。選取方式是視窗容器（stDialog）底下
     aria-label 為 Close 的按鈕；不改它的位置（position），只改外觀與大小。 */
  [data-testid="stDialog"] button[aria-label="Close"] {
    width:36px !important; height:36px !important; min-width:36px !important;
    border-radius:50% !important; padding:0 !important;
    background:#E24B4A !important; color:#ffffff !important; opacity:1 !important;
    display:flex !important; align-items:center; justify-content:center;
    box-shadow:0 1px 4px rgba(0,0,0,.28);
  }
  [data-testid="stDialog"] button[aria-label="Close"]:hover { background:#c93a39 !important; }
  [data-testid="stDialog"] button[aria-label="Close"] svg {
    width:18px !important; height:18px !important; color:#ffffff !important; fill:#ffffff;
  }
  [data-testid="stDialog"] button[aria-label="Close"] svg path { stroke:#ffffff; stroke-width:2.5; }
  .kpi {
    background:#fff; border-radius:12px; padding:14px 10px;
    box-shadow:0 1px 6px rgba(0,0,0,.08); text-align:center;
    min-width:0; overflow:hidden;
  }
  .kpi-v { font-size:22px; font-weight:800; color:#1a3a5c;
            white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .kpi-l { font-size:11px; color:#64748b; margin-top:4px;
            line-height:1.3; word-break:keep-all; }
  .mode-edit {
    background:#fef3c7; border-left:5px solid #f59e0b;
    padding:12px 16px; border-radius:6px; color:#92400e; font-weight:600;
  }
  .mode-view {
    background:#eff6ff; border-left:5px solid #2563a8;
    padding:12px 16px; border-radius:6px; color:#1e40af; font-size:14px;
  }
  /* 表格文字置中 */
  [data-testid="stDataFrame"] td,
  [data-testid="stDataFrame"] th {
    text-align: center !important;
    justify-content: center !important;
  }
  [data-testid="stDataFrame"] [data-testid="glideDataEditor"] .dvn-stack {
    justify-content: center !important;
  }
  .dvn-stack span { text-align: center !important; }
</style>
""", unsafe_allow_html=True)

# ─────────────────────────────────────────────────────────────────────────────
# 「窄框 + 確認鍵」共用元件：方框只佔約 1/3 版面寬度，旁邊貼一個確認鍵，
# 輸入/選擇後要按確認才會真的套用，避免每打一個字、每點一次 +/- 就整頁重跑。
# ─────────────────────────────────────────────────────────────────────────────
def narrow_text_with_confirm(label, state_key, key_prefix, help=None):
    """窄版文字輸入框（搜尋用）。回傳目前「已確認」的值。

    有個容易踩到的陷阱：使用者把框內文字清空後，如果沒有再按一次「確認」，
    畫面上看起來是空的，但實際套用的搜尋條件其實還是「清空前」最後一次確認的
    文字，導致篩選看起來莫名其妙搜不到任何東西。這裡當偵測到「使用者把框清成
    空白」時直接自動套用空字串，不用使用者多按一次確認，才不會卡住。
    """
    if state_key not in st.session_state:
        st.session_state[state_key] = ""
    col, _sp = st.columns([1, 2])
    with col:
        ci, cb = st.columns([4, 1], vertical_alignment="bottom")   # 確認鍵對齊框的底部，標題換行也不會跑掉
        with ci:
            draft = st.text_input(label, value=st.session_state[state_key], key=f"{key_prefix}_draft", help=help)
        with cb:
            if st.button("確認", key=f"{key_prefix}_confirm", use_container_width=True):
                st.session_state[state_key] = draft
                st.rerun()
    if draft == "" and st.session_state[state_key] != "":
        st.session_state[state_key] = ""
        st.rerun()
    return st.session_state[state_key]

def narrow_select_with_confirm(label, options, state_key, key_prefix):
    """窄版下拉選單。回傳目前「已確認」的值。"""
    if state_key not in st.session_state:
        st.session_state[state_key] = options[0]
    col, _sp = st.columns([1, 2])
    with col:
        ci, cb = st.columns([4, 1], vertical_alignment="bottom")   # 確認鍵對齊框的底部，標題換行也不會跑掉
        with ci:
            idx = options.index(st.session_state[state_key]) if st.session_state[state_key] in options else 0
            draft = st.selectbox(label, options, index=idx, key=f"{key_prefix}_draft")
        with cb:
            if st.button("確認", key=f"{key_prefix}_confirm", use_container_width=True):
                st.session_state[state_key] = draft
                st.rerun()
    return st.session_state[state_key]

def narrow_page_with_confirm(label, total_pages, state_key, key_prefix, flag_key=None):
    """頁碼切換：用「◀ 上一頁 / 下一頁 ▶」按鈕取代 -/+ 數字輸入框。
    每按一次只會換一頁、只觸發一次重新整理，不需要像文字/下拉選單那樣另外
    加確認鍵；到第一頁或最後一頁時對應的按鈕會自動變成不可點擊。
    flag_key（v3.10）：有給的話，換頁時把 st.session_state[flag_key] 設為 True，讓呼叫端在重跑後做額外動作（例如捲回表格開頭）。"""
    if state_key not in st.session_state:
        st.session_state[state_key] = 1
    st.session_state[state_key] = min(max(1, st.session_state[state_key]), total_pages)
    col, _sp = st.columns([1, 2])
    with col:
        st.caption(label)
        cp, ct, cn = st.columns([1, 1, 1])
        with cp:
            if st.button("◀ 上一頁", key=f"{key_prefix}_prev", use_container_width=True,
                         disabled=st.session_state[state_key] <= 1):
                st.session_state[state_key] -= 1
                if flag_key:
                    st.session_state[flag_key] = True
                st.rerun()
        with ct:
            st.markdown(
                f"<div style='text-align:center;padding-top:8px;font-weight:600;color:#000'>"
                f"{st.session_state[state_key]} / {total_pages}</div>", unsafe_allow_html=True)
        with cn:
            if st.button("下一頁 ▶", key=f"{key_prefix}_next", use_container_width=True,
                         disabled=st.session_state[state_key] >= total_pages):
                st.session_state[state_key] += 1
                if flag_key:
                    st.session_state[flag_key] = True
                st.rerun()
    return st.session_state[state_key]

# ─────────────────────────────────────────────────────────────────────────────
# 1. 常數
# ─────────────────────────────────────────────────────────────────────────────
def _get_admin_password():
    """優先從 Streamlit Secrets 讀取管理員密碼（.streamlit/secrets.toml 或
    Streamlit Cloud 的 Secrets 設定裡寫 ADMIN_PASSWORD = "你的密碼"），
    避免密碼明碼寫死在原始碼、進了 Git 版本紀錄就外洩。
    找不到 Secrets 設定時，退回程式內建的預設密碼（僅供本機測試，正式環境請務必改用 Secrets）。"""
    try:
        return st.secrets["ADMIN_PASSWORD"]
    except Exception:
        return "yk50001"   # ← 本機測試用預設密碼，正式部署請改在 Secrets 設定

ADMIN_PASSWORD = _get_admin_password()
TOTAL_KWH      = 1_911_641
FLOOR_AREA     = 12_378.27
DB_JSON        = "equipment_db.json"
ENB_JSON       = "enb_data.json"      # ← 能源基線追蹤資料存檔
LAYOUT_JSON    = "layout_settings.json"   # ← 版面格式設定存檔
ACTIVITY_LOG_JSON = "activity_log.json"   # ← 操作日誌存檔
BUILTIN_DATA_JSON = "builtin_equipment_data.json"  # ← 內建示範設備資料（含照片），與 app.py 分離存放

def _find_excel_file(keyword, fallback):
    """在目前工作目錄尋找檔名內含 keyword 的 .xlsx 檔（自動忽略 Excel 開啟時產生的
    ~$ 暫存鎖定檔）。因為實際檔案常有日期前綴（如「2025_12_15-XXX.xlsx」），
    用關鍵字比對比要求檔名完全一致更穩妥。

    若有多個符合，優先依『檔名中的日期』挑最新的一個（例如 2026_01_10 排在 2025_12_15 前面）；
    這比用檔案的『最後修改時間』可靠——因為部署在 Streamlit Cloud 時，
    每次重新部署都是重新 git checkout 整個專案，所有檔案的修改時間會被重設成同一個時間點，
    用修改時間排序在雲端環境會抓不準誰是真正比較新的檔案。
    完全找不到的話，回傳 fallback（維持原行為，後續程式用 os.path.exists 判斷即可）。"""
    try:
        candidates = [c for c in glob.glob(f"*{keyword}*.xlsx")
                      if not os.path.basename(c).startswith("~$")]
        if not candidates:
            return fallback

        def _sort_key(path):
            name = os.path.basename(path)
            m = re.search(r"(\d{4})[_-](\d{1,2})[_-](\d{1,2})", name)
            if m:
                y, mo, d = (int(x) for x in m.groups())
                return (1, y, mo, d)          # 檔名含日期：依日期排序，越新越前面
            return (0, 0, 0, 0)                # 檔名沒有日期：視為最舊，排在有日期的檔案之後
        candidates.sort(key=_sort_key, reverse=True)
        return candidates[0]
    except Exception:
        pass
    return fallback

# 這兩個檔名關鍵字要對應您實際的 Excel 檔名（不含日期前綴的部分即可）
EXCEL_FILE     = _find_excel_file("重大能源使用設備評估表", "重大能源使用設備評估表.xlsx")
ENB_EXCEL_FILE = _find_excel_file("各項能源基線追蹤表",     "各項能源基線追蹤表.xlsx")

SYSTEM_SHEETS = {
    "空壓系統": "表4-1、空壓系統",
    "空調系統": "表4-2、空調系統",
    "照明系統": "表4-3、照明系統",
    "製程系統": "表4-4、製程系統",
    "其他系統": "表4-5、其他系統",
}
# v3.10（C1）：儀表板「各系統用電占比／年耗電量」每個系統固定一色，兩張圖共用，顏色跟著系統走、不跟排序走；
# 刻意避開廠區圖已用的藍／橘／綠；「其他系統」用灰色表示非主要類別。已用色盲安全檢查（CVD ΔE ≥ 15）驗證。
SYSTEM_COLORS = {
    "製程系統": "#6a4ce2", "空調系統": "#008a17", "照明系統": "#f2a600",
    "空壓系統": "#ee7fac", "其他系統": "#a3a3a3",
}
SYSTEM_ICONS = {
    "空壓系統":"💨","空調系統":"❄️",
    "照明系統":"💡","製程系統":"⚙️","其他系統":"🔧",
}

# 能源基線追蹤（EnB）資料位於「另一份」Excel（ENB_EXCEL_FILE），
# 「每月單位產量耗能」與「整廠用電量」兩張表實際上疊放在同一個分頁裡，
# 分頁名稱含「全廠」與「能源基線」字樣（例如「2025年能源績效指標與能源基線-全廠」），
# 程式會自動抓最新年度、名稱最相符的分頁，不用每年手動改分頁名稱。


# ─────────────────────────────────────────────────────────────────────────────
# 2. ISO 50001 計算公式
# ─────────────────────────────────────────────────────────────────────────────
def score_consumption(kwh):
    if kwh < 2500:   return 1
    elif kwh < 5500: return 2
    elif kwh < 7500: return 3
    elif kwh < 10000: return 4
    else:            return 5

def score_power(kw):
    if kw < 2.5:   return 1
    elif kw < 5.0: return 2
    elif kw < 7.5: return 3
    elif kw < 10.0: return 4   # 依 Excel 表3-1a：7.5～未滿 10 kW 為 4 分，10 kW 以上為 5 分
    else:          return 5

def score_energy_share(kwh, total_kwh):
    """設備耗能估比評分：這台設備的年耗電量佔全廠年總用電的百分比。"""
    # 級距以原始 Excel「表3-2、優先改善項目鑑別因子」為準（耗能佔比 0～0.05%＝1 分、
    # 0.06～0.09%＝2、0.1～0.4%＝3、0.5～0.99%＝4、1% 以上＝5；中間的空隙依 Excel 查表邏輯
    # 歸到各級的下限，也就是 0.06%、0.1%、0.5%、1% 起算）。
    pct = (kwh / total_kwh * 100) if total_kwh else 0
    if pct < 0.06:  return 1
    elif pct < 0.1: return 2
    elif pct < 0.5: return 3
    elif pct < 1.0: return 4
    else:           return 5

def score_age(age_years):
    """設備老舊度評分：依「使用年數」評分。"""
    if age_years < 5:    return 1
    elif age_years < 10: return 2
    elif age_years < 15: return 3
    elif age_years < 20: return 4
    else:                return 5

def score_operation(hrs):
    """設備運轉度評分：依「年運轉時數」評分。"""
    if hrs <= 1460:   return 1
    elif hrs <= 2920: return 2
    elif hrs <= 4380: return 3
    elif hrs <= 5840: return 4
    else:             return 5

def calc_row(rec):
    """算 A 級（重大能源使用設備）的分數。
    如果這筆設備是從 Excel 匯入、Excel 裡本來就有算好「重大性評分」，優先直接採用
    Excel 的數字（跟官方 Excel 對得起來），只有手動新增、或編輯過數值之後（編輯表單
    存檔時會清掉 Excel 附帶的分數）才會由這裡自己重新用公式算一次。"""
    try:
        kw   = float(rec.get("消耗功率(kW)") or 0)
        load = float(rec.get("負載率") or 0)
        hrs  = float(rec.get("運轉時數(hr/年)") or 0)
        qty  = float(rec.get("設備數量") or 1)
        crit = float(rec.get("自評重大性") or 3)
        kwh  = kw * load * hrs * qty
        if rec.get("_xl_sc") is not None:
            sc  = round(float(rec["_xl_sc"]), 2)
            seu = rec.get("_xl_seu") or ("A" if sc >= 4.0 else "-")
        else:
            sc  = round(score_consumption(kwh)*0.3 + score_power(kw)*0.4 + crit*0.3, 2)
            seu = "A" if sc >= 4.0 else "-"
        return kwh, sc, seu
    except:
        return 0.0, 0.0, "-"

def calc_priority(rec, kwh):
    """優先改善項目鑑別（I 級）評分，對應「評分標準說明」頁面 tab2 的公式：
    優先改善評分 = 耗能估比×15% + 老舊度×30% + 運轉度×5% + 改善頻率×20% + 改善難易度×30%
    「能效改善頻率」「改善執行難易度」是廠內自評 1~5 分（跟「自評重大性」同一種輸入方式），
    沒有填過的舊資料預設抓 3 分（跟自評重大性的預設值一致），避免舊設備突然變成極端值。
    跟 calc_row 一樣，優先採用 Excel 原本就算好的分數；手動新增或編輯過的設備才會
    由這裡自己重新用級距公式計算。"""
    try:
        hrs   = float(rec.get("運轉時數(hr/年)") or 0)
        age   = float(rec.get("使用年數") or 0)
        freq  = float(rec.get("能效改善頻率") or 3)
        diff  = float(rec.get("改善執行難易度") or 3)
        if rec.get("_xl_pri_score") is not None:
            s_share = rec.get("_xl_pri_share")
            s_age   = rec.get("_xl_pri_age")
            s_op    = rec.get("_xl_pri_op")
            freq    = rec.get("_xl_pri_freq", freq)
            diff    = rec.get("_xl_pri_diff", diff)
            pri     = round(float(rec["_xl_pri_score"]), 2)
            lvl     = rec.get("_xl_pri_tag") or ("I" if pri >= 4.0 else "-")
        else:
            s_share = score_energy_share(kwh, TOTAL_KWH)
            s_age   = score_age(age)
            s_op    = score_operation(hrs)
            pri = round(s_share*0.15 + s_age*0.30 + s_op*0.05 + freq*0.20 + diff*0.30, 2)
            lvl = "I" if pri >= 4.0 else "-"
        return {
            "耗能估比分數": s_share, "老舊度分數": s_age, "運轉度分數": s_op,
            "改善頻率分數": freq, "改善難易度分數": diff,
            "優先改善評分": pri, "優先改善鑑別": lvl,
        }
    except:
        return {"耗能估比分數":0,"老舊度分數":0,"運轉度分數":0,"改善頻率分數":0,
                "改善難易度分數":0,"優先改善評分":0.0,"優先改善鑑別":"-"}

# ─────────────────────────────────────────────────────────────────────────────
# 3. Excel 讀取
# ─────────────────────────────────────────────────────────────────────────────
def _sf(v):
    try:
        if v is None: return None
        if isinstance(v, float) and math.isnan(v): return None
        return float(v)
    except:
        return None

def _si(v):
    """安全轉整數（給 Supabase 的 integer 欄位用，例如 install_year／age_years）。
    PostgREST 對 integer 欄位很嚴格，收到帶小數點的數字（如 18.0）會直接報錯，
    必須送真正的整數，不能送浮點數。"""
    try:
        if v is None: return None
        if isinstance(v, float) and math.isnan(v): return None
        return int(float(v))
    except:
        return None

# ── 數字或算式輸入（v3.9）：功率、年運轉時數可以打 8*23*12 這種算式，結果存數字、算式另外保存 ──
EXPR_FIELDS = {"消耗功率算式": "消耗功率(kW)", "運轉時數算式": "運轉時數(hr/年)"}
_EXPR_TRANS = str.maketrans({"＊": "*", "×": "*", "x": "*", "X": "*", "÷": "/", "／": "/", "＋": "+", "－": "-", "−": "-",
                             "（": "(", "）": ")", "．": ".", "０": "0", "１": "1", "２": "2", "３": "3", "４": "4",
                             "５": "5", "６": "6", "７": "7", "８": "8", "９": "9", "＝": "="})

def _norm_expr(s):
    """算式正規化：全形轉半形、× ÷ 轉 * /、去掉空白與開頭的 =、千分位逗號"""
    t = str(s or "").translate(_EXPR_TRANS)
    t = re.sub(r"\s+", "", t).lstrip("=")
    t = re.sub(r"(?<=\d),(?=\d{3}(\D|$))", "", t)
    return t

def _is_const_expr(t):
    return bool(t) and re.fullmatch(r"[0-9.+\-*/()]+", t) is not None

def parse_num_expr(s):
    """解析使用者輸入的數字或算式（只接受數字與 + - * / 括號，不執行任何程式）。
    回傳 (數值, 算式或 None, 錯誤或 None)：純數字時算式為 None；空白回傳 (None, None, None)。"""
    import ast as _ast
    t = _norm_expr(s)
    if t == "":
        return None, None, None
    if not _is_const_expr(t):
        return None, None, "只能輸入數字和 + − × ÷ 括號，例如 8*23*12"
    try:
        node = _ast.parse(t, mode="eval").body
        def ev(n):
            if isinstance(n, _ast.Constant) and isinstance(n.value, (int, float)):
                return float(n.value)
            if isinstance(n, _ast.UnaryOp) and isinstance(n.op, (_ast.UAdd, _ast.USub)):
                v = ev(n.operand)
                return -v if isinstance(n.op, _ast.USub) else v
            if isinstance(n, _ast.BinOp) and isinstance(n.op, (_ast.Add, _ast.Sub, _ast.Mult, _ast.Div)):
                a, b = ev(n.left), ev(n.right)
                if isinstance(n.op, _ast.Add): return a + b
                if isinstance(n.op, _ast.Sub): return a - b
                if isinstance(n.op, _ast.Mult): return a * b
                return a / b
            raise ValueError
        v = ev(node)
    except ZeroDivisionError:
        return None, None, "算式裡有除以 0"
    except Exception:
        return None, None, "算式格式不正確，例如 8*23*12"
    if v != v or v in (float("inf"), float("-inf")):
        return None, None, "算式結果不是有效數字"
    if v < 0:
        return None, None, "結果不能是負數"
    v = round(v, 6)
    plain = re.fullmatch(r"\d+(\.\d+)?", t) is not None
    return v, (None if plain else t), None

def _expr_display(rec, field):
    """編輯表單初值：有算式顯示算式，否則顯示數字（整數不帶 .0）"""
    ek = next((k for k, v in EXPR_FIELDS.items() if v == field), None)
    if ek and rec.get(ek):
        return str(rec[ek])
    v = _sf(rec.get(field))
    if v is None:
        return ""
    return f"{v:g}" if abs(v) < 1e15 else str(v)

def _xl_const_formulas(src, sheet, cells):
    """讀出指定工作表裡「純數字算式」公式（例如 =6*23*12、=5*0.745），回傳 {(列號1起, 欄號0起): 算式（不含 =）}。
    cells：要看的欄號集合。引用其他儲存格的公式（=H4*I4）不算。讀不到就回傳 {}。"""
    try:
        import openpyxl as _opx
        if isinstance(src, (bytes, bytearray)):
            src = BytesIO(src)
        elif hasattr(src, "seek"):
            src.seek(0)
        wb = _opx.load_workbook(src, read_only=True, data_only=False)
        if sheet not in wb.sheetnames:
            return {}
        out = {}
        mx = max(cells) + 1
        for r_i, row in enumerate(wb[sheet].iter_rows(max_col=mx, values_only=True), start=1):
            for c in cells:
                v = row[c] if c < len(row) else None
                if isinstance(v, str) and v.startswith("="):
                    t = _norm_expr(v)
                    if _is_const_expr(t) and re.search(r"[+\-*/]", t):
                        out[(r_i, c)] = t
        wb.close()
        return out
    except Exception:
        return {}

def read_system(sheet, sys_label, src=None, with_rows=False, raw=None):
    """src：要讀的 Excel（路徑、BytesIO 或 pd.ExcelFile）；不給就讀伺服器上的 EXCEL_FILE。
    with_rows=True 時每筆另帶 "_xl_row"（Excel 列號，從 1 起算），給「合併回 Excel」寫回原儲存格用。
    raw：原始檔（bytes 或路徑）；給了就一併讀出功率、運轉時數儲存格裡的純數字算式（v3.9）。"""
    try:
        df = pd.read_excel(src if src is not None else EXCEL_FILE, sheet_name=sheet, header=None)
    except Exception as e:
        st.warning(f"無法讀取工作表 {sheet}：{e}")
        return []

    lit   = "照明" in sheet
    kw_c  = 9  if lit else 7
    qty_c = 10 if lit else 8
    ld_c  = 11 if lit else 9
    hrs_c = 13 if lit else 11
    yr_c  = 14 if lit else 12
    age_c = 15 if lit else 13
    cr_c  = 20 if lit else 18

    # Excel 本身在「重大性評分」「優先改善評分」這兩個區塊已經算好分數了（跟表4-x 這幾張
    # 系統分頁裡欄位順序一致，照明因為多了「容量規格」「安定器型式」兩欄，所以整組都要
    # 往右位移 2 欄）。這裡把 Excel 已經算好的分數也一起讀進來，優先信任 Excel 的數字，
    # 不用再靠 Python 自己重新用級距去猜（尤其是「設備耗能估比」那個級距在原始 Excel 裡
    # 文字有點跑掉、對不太準）。
    off = 2 if lit else 0
    freq_raw_c   = 17 + off   # 能效改善頻率（自評，1~5分）
    diff_raw_c   = 19 + off   # 改善執行難易度（自評，1~5分）
    xl_kwh_sc_c  = 20 + off   # 單一設備耗能量分數
    xl_kw_sc_c   = 21 + off   # 單一設備消耗功率分數
    xl_sc_c      = 23 + off   # 重大性評分（總分）
    xl_seu_c     = 24 + off   # 重大能源設備鑑別（A／-）
    xl_share_c   = 25 + off   # 設備耗能估比分數
    xl_age_c     = 26 + off   # 設備老舊度分數
    xl_op_c      = 27 + off   # 設備運轉度分數
    xl_freq_sc_c = 28 + off   # 能效改善頻率分數（跟 freq_raw 通常同一個值）
    xl_diff_sc_c = 29 + off   # 改善執行難易度分數（跟 diff_raw 通常同一個值）
    xl_pri_c     = 30 + off   # 優先改善評分（總分）
    xl_pri_tag_c = 31 + off   # 優先改善項目鑑別（I／-）

    _exprs = _xl_const_formulas(raw, sheet, {kw_c, hrs_c}) if raw is not None else {}
    skip = {
        '', 'nan', '設備名稱', '設備總耗電量', 'A級設備耗電量',
        'A', 'I', '設備總耗能量', 'A級設備耗能量'
    }

    def g(row, c):
        if c >= len(row): return None
        v = row.iloc[c]
        if v is None: return None
        try:
            if isinstance(v, float) and math.isnan(v): return None
        except: pass
        return v

    recs = []
    for i, row in df.iterrows():
        if i < 2: continue
        name = row.iloc[1] if len(row) > 1 else None
        if name is None: continue
        try:
            if isinstance(name, float) and math.isnan(name): continue
        except: pass
        if str(name).strip() in skip: continue

        recs.append({
            "系統別":         sys_label,
            "設備名稱":       str(g(row, 1) or ""),
            "設備編號":       str(g(row, 2) or ""),
            "設備型式":       str(g(row, 3) or ""),
            "設備部門":       str(g(row, 6 if lit else 4) or ""),
            "所在棟別":       str(g(row, 7 if lit else 5) or ""),
            "所在樓層":       str(g(row, 8 if lit else 6) or ""),
            "消耗功率(kW)":   _sf(g(row, kw_c)),
            "設備數量":       _sf(g(row, qty_c)),
            "負載率":         _sf(g(row, ld_c)),
            "運轉時數(hr/年)": _sf(g(row, hrs_c)),
            "設備年份":       _sf(g(row, yr_c)),
            "使用年數":       _sf(g(row, age_c)),
            "自評重大性":     _sf(g(row, cr_c)),
            "設備管理者":     str(g(row, 36 if lit else 34) or ""),
            "外包商承攬商":   str(g(row, 35 if not lit else 37) or ""),
            "相關變數":       str(g(row, 36 if not lit else 38) or ""),
            "外觀照片":       None,
            "銘牌照片":       None,
            "能效改善頻率":   _sf(g(row, freq_raw_c)),
            "改善執行難易度": _sf(g(row, diff_raw_c)),
            "_xl_seu_kwh_score": _sf(g(row, xl_kwh_sc_c)),
            "_xl_seu_kw_score":  _sf(g(row, xl_kw_sc_c)),
            "_xl_sc":            _sf(g(row, xl_sc_c)),
            "_xl_seu":           (str(g(row, xl_seu_c)).strip() if g(row, xl_seu_c) is not None else None),
            "_xl_pri_share":     _sf(g(row, xl_share_c)),
            "_xl_pri_age":       _sf(g(row, xl_age_c)),
            "_xl_pri_op":        _sf(g(row, xl_op_c)),
            "_xl_pri_freq":      _sf(g(row, xl_freq_sc_c)),
            "_xl_pri_diff":      _sf(g(row, xl_diff_sc_c)),
            "_xl_pri_score":     _sf(g(row, xl_pri_c)),
            "_xl_pri_tag":       (str(g(row, xl_pri_tag_c)).strip() if g(row, xl_pri_tag_c) is not None else None),
        })
        if with_rows:
            recs[-1]["_xl_row"] = int(i) + 1
        if _exprs:
            recs[-1]["消耗功率算式"] = _exprs.get((int(i) + 1, kw_c))
            recs[-1]["運轉時數算式"] = _exprs.get((int(i) + 1, hrs_c))
    return recs

# ─────────────────────────────────────────────────────────────────────────────
# 3-1. 能源基線追蹤（EnB）Excel 匯入
#      設計原則：用「關鍵字」比對 B 欄文字內容來定位資料列，不依賴固定的列號，
#      這樣即使日後在 Excel 裡插入/刪除列、或年度字樣從「114年」變成「115年」，
#      只要關鍵字還在，程式仍然讀得到正確的資料。
# ─────────────────────────────────────────────────────────────────────────────
def _find_label_rows(df, keyword, col=1, exclude=None):
    """在指定欄（預設 B 欄，index=1）中尋找所有『內含』keyword 的列，依序回傳列索引清單"""
    exclude = exclude or []
    idxs = []
    for i in range(len(df)):
        v = df.iloc[i, col] if col < df.shape[1] else None
        if v is None:
            continue
        s = str(v).strip()
        if s and keyword in s and not any(ex in s for ex in exclude):
            idxs.append(i)
    return idxs

def _find_cell(df, text):
    """尋找內容『內含』text 的第一個儲存格，回傳 (row, col)；找不到回傳 None"""
    for r in range(len(df)):
        for c in range(df.shape[1]):
            v = df.iloc[r, c]
            if v is not None and text in str(v):
                return (r, c)
    return None

def _read_month_row(df, row_idx, col_start=2, n=12):
    """從指定列讀出連續 n 個月份的數值（欄位從 col_start，預設 C 欄=index 2 起算）"""
    vals = []
    for i in range(n):
        c = col_start + i
        v = df.iloc[row_idx, c] if (row_idx is not None and c < df.shape[1]) else None
        vals.append(_sf(v))
    return vals

def _read_diff_table(df):
    """讀取『差異分析』附表（月份／原因／預防處置），回傳 (reason[12], action[12])；找不到回傳 (None, None)"""
    pos = _find_cell(df, "原因")
    if not pos:
        return None, None
    r0, c_reason = pos
    c_action = None
    for c in range(df.shape[1]):
        v = df.iloc[r0, c]
        if v is not None and "預防" in str(v):
            c_action = c
            break
    if c_action is None:
        return None, None
    reasons, actions = [], []
    for i in range(12):
        rr = r0 + 1 + i
        rv = df.iloc[rr, c_reason] if rr < len(df) else None
        av = df.iloc[rr, c_action] if rr < len(df) else None
        reasons.append(str(rv).strip() if (rv is not None and pd.notna(rv)) else "")
        actions.append(str(av).strip() if (av is not None and pd.notna(av)) else "")
    return reasons, actions

def _load_enb_sheet():
    """載入能源基線追蹤 Excel 中，名稱同時含「全廠」與「能源基線」字樣的分頁
    （例如「2025年能源績效指標與能源基線-全廠」），回傳 (df, error_msg)。
    若有多個年度的分頁同時存在，取名稱排序最後者（通常代表最新年度）。"""
    if not os.path.exists(ENB_EXCEL_FILE):
        return None, f"找不到能源基線追蹤 Excel 檔案（預期檔名內含「各項能源基線追蹤表」，目前查無此檔案）"
    try:
        xls = pd.ExcelFile(ENB_EXCEL_FILE)
        matches = [s for s in xls.sheet_names if ("全廠" in s and "能源基線" in s)]
        if not matches:
            return None, f"在「{ENB_EXCEL_FILE}」中找不到名稱同時含「全廠」與「能源基線」字樣的分頁"
        matches.sort(reverse=True)   # 年度數字較大（較新）排前面
        df = pd.read_excel(ENB_EXCEL_FILE, sheet_name=matches[0], header=None)
        return df, None
    except Exception as e:
        return None, f"讀取「{ENB_EXCEL_FILE}」時發生錯誤：{e}"

def read_enb_monthly_unit_from_excel():
    """從 Excel 讀取『每月單位產量耗能』能源基線追蹤表，回傳 (data_dict, error_msg)"""
    df, err = _load_enb_sheet()
    if err:
        return None, err

    # 「全廠」分頁裡『單位產量耗能』與『整廠用電量』兩張表疊在一起，
    # 以「整廠用電量」標題所在列為界，只在它上面的區塊裡找單位產量耗能的資料，
    # 避免兩張表都有的「標準基線」「調整時機」等關鍵字互相搶到錯誤的列。
    split_pos = _find_cell(df, "整廠用電量")
    unit_df = df.iloc[:split_pos[0]].reset_index(drop=True) if split_pos else df

    kwh_rows  = _find_label_rows(unit_df, "用電量", exclude=["指標", "績效"])
    prod_rows = _find_label_rows(unit_df, "產量", exclude=["指標", "績效"])
    std_rows  = _find_label_rows(unit_df, "標準基線", exclude=["指標", "績效"])
    adj_rows  = _find_label_rows(unit_df, "調整時機", exclude=["指標", "績效"])
    note_rows = _find_label_rows(unit_df, "備註", exclude=["指標", "績效"])

    if not (kwh_rows and prod_rows and std_rows and adj_rows):
        return None, ("找不到「每月單位產量耗能」表的必要資料列（用電量／產量／標準基線／調整時機），"
                       "請確認分頁格式是否與範本一致。")

    adj_upper_row = adj_rows[0]
    adj_lower_row = adj_upper_row + 1  # 下限通常緊接在上限列下方、沒有文字標籤

    data = {
        "kwh":        _read_month_row(unit_df, kwh_rows[0]),
        "production": _read_month_row(unit_df, prod_rows[0]),
        "std":        _read_month_row(unit_df, std_rows[0]),
        "adj_upper":  _read_month_row(unit_df, adj_upper_row),
        "adj_lower":  _read_month_row(unit_df, adj_lower_row),
        "note": (
            [str(v).strip() if (v is not None and pd.notna(v)) else ""
             for v in [unit_df.iloc[note_rows[0], 2 + i] if (2 + i) < unit_df.shape[1] else None for i in range(12)]]
            if note_rows else [""] * 12
        ),
    }
    reasons, actions = _read_diff_table(unit_df)
    data["reason"] = reasons if reasons else [""] * 12
    data["action"] = actions if actions else [""] * 12
    return data, None

def read_enb_plant_from_excel():
    """從 Excel 讀取『整廠用電量』能源基線追蹤表，回傳 (data_dict, error_msg)"""
    df, err = _load_enb_sheet()
    if err:
        return None, err

    split_pos = _find_cell(df, "整廠用電量")
    if not split_pos:
        return None, "在能源基線追蹤分頁中找不到「整廠用電量」子表標題"
    plant_df = df.iloc[split_pos[0]:].reset_index(drop=True)

    actual_rows = _find_label_rows(plant_df, "整廠電量", exclude=["標準基線", "調整", "指標", "績效"])
    base_rows   = _find_label_rows(plant_df, "標準基線", exclude=["指標", "績效"])
    adj_rows    = _find_label_rows(plant_df, "調整時機", exclude=["指標", "績效"])

    if not (actual_rows and base_rows and adj_rows):
        return None, ("找不到「整廠用電量」表的必要資料列（整廠電量／標準基線／調整時機），"
                       "請確認分頁格式是否與範本一致（年度字樣如「114年」可自行更動，"
                       "只要保留「整廠電量」「標準基線」「調整時機」等關鍵字即可）。")

    adj_upper_row = adj_rows[0]
    adj_lower_row = adj_upper_row + 1  # 下限通常緊接在上限列下方、沒有文字標籤

    data = {
        "actual":        _read_month_row(plant_df, actual_rows[0]),
        "baseline_prev": _read_month_row(plant_df, base_rows[0]),
        "adj_upper":     _read_month_row(plant_df, adj_upper_row),
        "adj_lower":     _read_month_row(plant_df, adj_lower_row),
    }
    reasons, actions = _read_diff_table(plant_df)
    data["reason"] = reasons if reasons else [""] * 12
    data["action"] = actions if actions else [""] * 12
    return data, None

# ─────────────────────────────────────────────────────────────────────────────
# 3-2. 能源基線追蹤（EnB）－重大能源使用設備（個別設備，如研磨機、大型攪拌機）
#      這些子表是「動態偵測」的：只要 Excel 分頁裡有一個標題列符合
#      「20XX年能源績效指標-OOO」的格式，程式就會自動當成一組新的追蹤子表來讀取，
#      不需要在程式碼裡逐一寫死設備名稱；日後在 Excel 裡新增第三、第四台設備的
#      追蹤表，只要照相同版面（標題／月份／分子／分母／標準基線／調整時機）填寫，
#      系統就會自動抓到。
# ─────────────────────────────────────────────────────────────────────────────
def _find_block_title_rows(df, keyword="能源績效指標"):
    """尋找子表標題列（例如：2025年能源績效指標-大型攪拌機系統單位產量耗能），
    回傳 [(列索引, 完整標題文字, 擷取出的設備／子表名稱), ...]"""
    blocks = []
    for i in range(len(df)):
        v = df.iloc[i, 1] if df.shape[1] > 1 else None
        if v is None or not pd.notna(v):
            continue
        s = str(v).strip()
        if keyword in s:
            m = re.search(r"能源績效指標-(.+)", s)
            name = m.group(1).strip() if m else s
            blocks.append((i, s, name))
    return blocks

def _extract_month_header(df, row_idx, col_start=2):
    """從『月份』標頭列讀出實際出現的月份數字（如 [4,5,6,7,8,9,10,11,12]），
    遇到非『N月』格式或空白儲存格就停止"""
    months = []
    c = col_start
    while c < df.shape[1]:
        v = df.iloc[row_idx, c]
        if v is None or (isinstance(v, float) and pd.isna(v)):
            break
        m = re.match(r"^(\d{1,2})月$", str(v).strip())
        if not m:
            break
        months.append(int(m.group(1)))
        c += 1
    return months

def _read_values_by_count(df, row_idx, n, col_start=2):
    """讀出從 col_start 起連續 n 個儲存格的數值"""
    vals = []
    for i in range(n):
        c = col_start + i
        v = df.iloc[row_idx, c] if (row_idx is not None and c < df.shape[1]) else None
        vals.append(_sf(v))
    return vals

def _read_equipment_diff_table(df):
    """讀取子表自己的差異分析附表，回傳 {月份數字: {"reason":.., "action":..}}"""
    pos = _find_cell(df, "原因")
    if not pos:
        return {}
    r0, c_reason = pos
    c_month = c_action = None
    for c in range(df.shape[1]):
        v = df.iloc[r0, c]
        if v is None:
            continue
        if c_month is None and "月份" in str(v):
            c_month = c
        if c_action is None and "預防" in str(v):
            c_action = c
    if c_month is None or c_action is None:
        return {}
    result = {}
    r = r0 + 1
    while r < len(df):
        mv = df.iloc[r, c_month]
        if mv is None or (isinstance(mv, float) and pd.isna(mv)):
            break
        m = re.match(r"^(\d{1,2})月$", str(mv).strip())
        if not m:
            break
        rv, av = df.iloc[r, c_reason], df.iloc[r, c_action]
        result[int(m.group(1))] = {
            "reason": str(rv).strip() if (rv is not None and pd.notna(rv)) else "",
            "action": str(av).strip() if (av is not None and pd.notna(av)) else "",
        }
        r += 1
    return result

def read_enb_equipment_from_excel():
    """從能源基線追蹤 Excel 讀取『重大能源使用設備』分頁裡所有動態偵測到的子表，
    回傳 (equipment_list, error_msg)"""
    if not os.path.exists(ENB_EXCEL_FILE):
        return None, f"找不到能源基線追蹤 Excel 檔案（預期檔名內含「各項能源基線追蹤表」，目前查無此檔案）"
    try:
        xls = pd.ExcelFile(ENB_EXCEL_FILE)
        matches = [s for s in xls.sheet_names if "重大能源使用設備" in s]
        if not matches:
            return None, f"在「{ENB_EXCEL_FILE}」中找不到名稱含「重大能源使用設備」字樣的分頁"
        matches.sort(reverse=True)
        df = pd.read_excel(ENB_EXCEL_FILE, sheet_name=matches[0], header=None)
    except Exception as e:
        return None, f"讀取「{ENB_EXCEL_FILE}」時發生錯誤：{e}"

    blocks = _find_block_title_rows(df)
    if not blocks:
        return None, f"在「{matches[0]}」分頁中找不到任何子表標題（預期格式如「20XX年能源績效指標-OOO」）"

    equipment_list = []
    for i, (row_idx, full_title, name) in enumerate(blocks):
        end_row = blocks[i + 1][0] if i + 1 < len(blocks) else len(df)
        block_df = df.iloc[row_idx:end_row].reset_index(drop=True)

        month_rows = _find_label_rows(block_df, "月份")
        if not month_rows:
            continue
        months = _extract_month_header(block_df, month_rows[0])
        if not months:
            continue
        n = len(months)

        numer_row, denom_row = month_rows[0] + 1, month_rows[0] + 2
        numer_label = (str(block_df.iloc[numer_row, 1]).strip()
                       if numer_row < len(block_df) and pd.notna(block_df.iloc[numer_row, 1]) else "數值1")
        denom_label = (str(block_df.iloc[denom_row, 1]).strip()
                       if denom_row < len(block_df) and pd.notna(block_df.iloc[denom_row, 1]) else "數值2")

        std_rows = _find_label_rows(block_df, "標準基線")
        adj_rows = _find_label_rows(block_df, "調整時機")

        equipment_list.append({
            "title":            name,
            "numerator_label":  numer_label,
            "denominator_label": denom_label,
            "months":           months,
            "numerator":        _read_values_by_count(block_df, numer_row, n),
            "denominator":      _read_values_by_count(block_df, denom_row, n),
            "std":              _read_values_by_count(block_df, std_rows[0], n) if std_rows else [None] * n,
            "adj_upper":        _read_values_by_count(block_df, adj_rows[0], n) if adj_rows else [None] * n,
            "adj_lower":        _read_values_by_count(block_df, adj_rows[0] + 1, n) if adj_rows else [None] * n,
            "diff":             _read_equipment_diff_table(block_df),
        })

    if not equipment_list:
        return None, f"在「{matches[0]}」分頁中找到子表標題，但都無法解析出月份／數值資料，請確認版面格式。"
    return equipment_list, None

# ─────────────────────────────────────────────────────────────────────────────
# 3-3. 能源基線追蹤（EnB）多年度（v3.8）：上傳整份「各項能源基線追蹤表」Excel 解析
#      - 「YYYY年…能源基線-全廠」分頁 → 該年度「單位產量耗能」「整廠用電量」
#      - 「YYYY年…重大能源使用設備」分頁 → 該年度設備子表（大型攪拌機、研磨機…）
#      - 比最新績效年度更新的年份（例如 2026）：由「各年度整廠用電」「各年度整廠產量」原始數據計算，沒有基線
#      - 其餘分頁（各電號用電、各單位產量、各機台數據、隱藏分頁…）屬限制資料，只有管理員能看
#      注意：這份 Excel 的圖表 XML 讓 openpyxl 完整模式無法開啟，只能用 pandas（唯讀）讀值；
#      原始檔一律原封不動保存與下載，絕不用程式重新產生。
# ─────────────────────────────────────────────────────────────────────────────
ENB_ITEMS = {                      # 頁面代碼 → (選單名稱, 資料位置)
    "unit":    "單位產量耗能",
    "plant":   "整廠用電量",
    "mixer":   "大型攪拌機系統單位產量耗能",
    "grinder": "研磨機系統能源效率",
}
ENB_EQ_KEYWORD = {"mixer": "攪拌機", "grinder": "研磨機"}

def _enb_year_of(name):
    m = re.match(r"\s*(\d{4})\s*年", str(name or ""))
    return int(m.group(1)) if m else None

def _enb_read_diff_by_label(df, year=None):
    """差異分析附表依「月份」欄的文字對應月份（N月，或 YYYY年N月 且年份相符），
    避免 Excel 少填一列（例如 2024 年缺 9 月那列）時整排錯位；回傳 (reason[12], action[12]) 或 (None, None)"""
    pos = _find_cell(df, "原因")
    if not pos:
        return None, None
    r0, c_reason = pos
    c_month = c_action = None
    for c in range(df.shape[1]):
        v = df.iloc[r0, c]
        if v is None or (isinstance(v, float) and pd.isna(v)):
            continue
        if c_month is None and "月份" in str(v):
            c_month = c
        if c_action is None and "預防" in str(v):
            c_action = c
    if c_month is None or c_action is None:
        return _read_diff_table(df)
    reasons, actions = [""] * 12, [""] * 12
    for rr in range(r0 + 1, min(r0 + 20, len(df))):
        mv = df.iloc[rr, c_month]
        if mv is None or (isinstance(mv, float) and pd.isna(mv)):
            continue
        m = re.match(r"^\s*(?:(\d{4})\s*年)?\s*(\d{1,2})\s*月\s*$", str(mv))
        if not m:
            continue
        if m.group(1) and year and int(m.group(1)) != int(year):
            continue
        k = int(m.group(2)) - 1
        if 0 <= k < 12:
            rv, av = df.iloc[rr, c_reason], df.iloc[rr, c_action]
            reasons[k] = str(rv).strip() if (rv is not None and pd.notna(rv)) else ""
            actions[k] = str(av).strip() if (av is not None and pd.notna(av)) else ""
    return reasons, actions

def _enb_split_unit_plant(df):
    """「全廠」分頁裡單位產量耗能與整廠用電量疊在一起：以子表標題（能源績效指標-…整廠用電量）切開；
    找不到標題時退回舊做法（第一個含「整廠用電量」的儲存格）"""
    blocks = _find_block_title_rows(df)
    for r, title, _n in blocks:
        if "整廠用電量" in title:
            return r
    pos = _find_cell(df, "整廠用電量")
    return pos[0] if pos else None

def _enb_parse_unit_df(df, year=None):
    split = _enb_split_unit_plant(df)
    unit_df = df.iloc[:split].reset_index(drop=True) if split else df
    kwh_rows  = _find_label_rows(unit_df, "用電量", exclude=["指標", "績效"])
    prod_rows = _find_label_rows(unit_df, "產量", exclude=["指標", "績效"])
    std_rows  = _find_label_rows(unit_df, "標準基線", exclude=["指標", "績效"])
    adj_rows  = _find_label_rows(unit_df, "調整時機", exclude=["指標", "績效"])
    note_rows = _find_label_rows(unit_df, "備註", exclude=["指標", "績效"])
    if not (kwh_rows and prod_rows and std_rows and adj_rows):
        return None, "找不到「每月單位產量耗能」表的必要資料列（用電量／產量／標準基線／調整時機）"
    data = {
        "kwh":        _read_month_row(unit_df, kwh_rows[0]),
        "production": _read_month_row(unit_df, prod_rows[0]),
        "std":        _read_month_row(unit_df, std_rows[0]),
        "adj_upper":  _read_month_row(unit_df, adj_rows[0]),
        "adj_lower":  _read_month_row(unit_df, adj_rows[0] + 1),
        "note": ([str(v).strip() if (v is not None and pd.notna(v)) else ""
                  for v in [unit_df.iloc[note_rows[0], 2 + i] if (2 + i) < unit_df.shape[1] else None for i in range(12)]]
                 if note_rows else [""] * 12),
    }
    reasons, actions = _enb_read_diff_by_label(unit_df, year)
    data["reason"] = reasons if reasons else [""] * 12
    data["action"] = actions if actions else [""] * 12
    return data, None

def _enb_parse_plant_df(df, year=None):
    split = _enb_split_unit_plant(df)
    if split is None:
        return None, "找不到「整廠用電量」子表標題"
    plant_df = df.iloc[split:].reset_index(drop=True)
    actual_rows = _find_label_rows(plant_df, "整廠電量", exclude=["標準基線", "調整", "指標", "績效"])
    base_rows   = _find_label_rows(plant_df, "標準基線", exclude=["指標", "績效"])
    adj_rows    = _find_label_rows(plant_df, "調整時機", exclude=["指標", "績效"])
    if not (actual_rows and base_rows and adj_rows):
        return None, "找不到「整廠用電量」表的必要資料列（整廠電量／標準基線／調整時機）"
    data = {
        "actual":        _read_month_row(plant_df, actual_rows[0]),
        "baseline_prev": _read_month_row(plant_df, base_rows[0]),
        "adj_upper":     _read_month_row(plant_df, adj_rows[0]),
        "adj_lower":     _read_month_row(plant_df, adj_rows[0] + 1),
    }
    reasons, actions = _enb_read_diff_by_label(plant_df, year)
    data["reason"] = reasons if reasons else [""] * 12
    data["action"] = actions if actions else [""] * 12
    return data, None

def _enb_parse_equipment_df(df):
    blocks = _find_block_title_rows(df)
    out = []
    for i, (row_idx, full_title, name) in enumerate(blocks):
        end_row = blocks[i + 1][0] if i + 1 < len(blocks) else len(df)
        block_df = df.iloc[row_idx:end_row].reset_index(drop=True)
        month_rows = _find_label_rows(block_df, "月份")
        if not month_rows:
            continue
        months = _extract_month_header(block_df, month_rows[0])
        if not months:
            continue
        n = len(months)
        numer_row, denom_row = month_rows[0] + 1, month_rows[0] + 2
        lab = lambda r, d: (str(block_df.iloc[r, 1]).strip() if r < len(block_df) and pd.notna(block_df.iloc[r, 1]) else d)
        std_rows = _find_label_rows(block_df, "標準基線")
        adj_rows = _find_label_rows(block_df, "調整時機")
        out.append({
            "title": name, "numerator_label": lab(numer_row, "數值1"), "denominator_label": lab(denom_row, "數值2"),
            "months": months,
            "numerator": _read_values_by_count(block_df, numer_row, n),
            "denominator": _read_values_by_count(block_df, denom_row, n),
            "std": _read_values_by_count(block_df, std_rows[0], n) if std_rows else [None] * n,
            "adj_upper": _read_values_by_count(block_df, adj_rows[0], n) if adj_rows else [None] * n,
            "adj_lower": _read_values_by_count(block_df, adj_rows[0] + 1, n) if adj_rows else [None] * n,
            "diff": {str(k): v for k, v in _read_equipment_diff_table(block_df).items()},
        })
    return out

def _enb_month_vals(row, c0, n=12):
    vals = []
    for i in range(n):
        v = row[c0 + i] if c0 + i < len(row) else None
        f = _sf(v)
        vals.append(f)
    return vals

def _enb_parse_raw_power(xls):
    """「各年度整廠用電」：每個「YYYY年全廠用電量」區塊 → {年: {"plant": 全廠每月總和, "unit_kwh": 一二廠全廠實際用電（沒有就台電端用電）}}"""
    sh = next((x for x in xls.sheet_names if "整廠用電" in x and "績效" not in x), None)
    if not sh:
        return {}
    df = pd.read_excel(xls, sheet_name=sh, header=None)
    out, year, grp, row12 = {}, None, None, {}
    for i in range(len(df)):
        row = list(df.iloc[i])
        c0 = str(row[0]).strip() if pd.notna(row[0]) else ""
        y = _enb_year_of(c0) if ("用電量" in c0) else None
        if y:
            year, grp, row12 = y, None, {}
            out[year] = {"plant": None, "unit_kwh": None}
            continue
        if year is None:
            continue
        fac = str(row[1]).strip() if len(row) > 1 and pd.notna(row[1]) else ""
        src = str(row[2]).strip() if len(row) > 2 and pd.notna(row[2]) else ""
        if fac:
            grp = fac
        if "全廠每月總和" in c0 or "全廠每月總和" in fac:
            out[year]["plant"] = _enb_month_vals(row, 3)
            grp = None
        elif grp == "一二廠" and src:
            row12[src] = _enb_month_vals(row, 3)
            out[year]["unit_kwh"] = row12.get("全廠實際用電") or row12.get("台電端用電")
    return out

def _enb_parse_raw_production(xls):
    """「各年度整廠產量」：每個「YYYY年製造單位…」區塊 → {年: 各單位產量逐月加總}"""
    sh = next((x for x in xls.sheet_names if "整廠產量" in x), None)
    if not sh:
        return {}
    df = pd.read_excel(xls, sheet_name=sh, header=None)
    out, year = {}, None
    for i in range(len(df)):
        row = list(df.iloc[i])
        c0 = str(row[0]).strip() if pd.notna(row[0]) else ""
        y = _enb_year_of(c0)
        if y and ("製造" in c0 or "產量" in c0):
            year = y; out[year] = [None] * 12
            continue
        if year is None or not c0 or c0 in ("噸",) or not re.match(r"^[A-Za-z0-9]+$", c0):
            continue
        vals = _enb_month_vals(row, 2)
        out[year] = [((a or 0) + (b or 0)) if (a is not None or b is not None) else None for a, b in zip(out[year], vals)]
    return out

def parse_enb_workbook(file_bytes):
    """解析整份 Excel。回傳 (結果, 錯誤)。結果：
    {"years": {"2025": {"monthly_unit":…, "plant":…, "equipment":[…], "computed": {"monthly_unit":bool,"plant":bool}}},
     "perf_sheets": [...], "restricted_sheets": [...], "hidden_sheets": [...], "warnings": [...]}"""
    try:
        xls = pd.ExcelFile(BytesIO(file_bytes))
    except Exception as e:
        return None, f"無法讀取這份 Excel：{type(e).__name__}：{e}"
    years, perf, warns = {}, [], []
    for sh in xls.sheet_names:
        y = _enb_year_of(sh)
        if not y:
            continue
        if "全廠" in sh and "能源基線" in sh:
            df = pd.read_excel(xls, sheet_name=sh, header=None)
            u, ue = _enb_parse_unit_df(df, y)
            pl, pe = _enb_parse_plant_df(df, y)
            yd = years.setdefault(str(y), {})
            yd.setdefault("_sheet", {}).update({"unit": sh, "plant": sh})
            if u: yd["monthly_unit"] = u
            else: warns.append(f"「{sh}」：{ue}")
            if pl: yd["plant"] = pl
            else: warns.append(f"「{sh}」：{pe}")
            perf.append(sh)
        elif "重大能源使用設備" in sh:
            df = pd.read_excel(xls, sheet_name=sh, header=None)
            eq = _enb_parse_equipment_df(df)
            if eq:
                years.setdefault(str(y), {})["equipment"] = eq
                years[str(y)].setdefault("_sheet", {}).update({"mixer": sh, "grinder": sh})
                perf.append(sh)
            else:
                warns.append(f"「{sh}」：找不到可解析的設備子表")
    # 比最新績效年度更新的年份：由原始數據計算（沒有基線）
    perf_years = [int(k) for k, v in years.items() if v.get("monthly_unit") or v.get("plant")]
    last = max(perf_years) if perf_years else 0
    power, prod = _enb_parse_raw_power(xls), _enb_parse_raw_production(xls)
    for y in sorted(set(power) | set(prod)):
        if y <= last:
            continue
        yd = years.setdefault(str(y), {})
        comp = yd.setdefault("computed", {})
        pw, pr = power.get(y, {}), prod.get(y)
        if pw.get("unit_kwh") and pr:
            prod12 = [v if v else None for v in pr]
            yd["monthly_unit"] = {"kwh": pw["unit_kwh"], "production": prod12,
                                  "std": [None] * 12, "adj_upper": [None] * 12, "adj_lower": [None] * 12,
                                  "note": [""] * 12, "reason": [""] * 12, "action": [""] * 12}
            comp["monthly_unit"] = True
        if pw.get("plant"):
            yd["plant"] = {"actual": [v if v else None for v in pw["plant"]], "baseline_prev": [None] * 12,
                           "adj_upper": [None] * 12, "adj_lower": [None] * 12,
                           "reason": [""] * 12, "action": [""] * 12}
            comp["plant"] = True
    try:
        import openpyxl as _opx
        _wb = _opx.load_workbook(BytesIO(file_bytes), read_only=True)
        hidden = [ws.title for ws in _wb.worksheets if ws.sheet_state != "visible"]
        _wb.close()
    except Exception:
        hidden = []
    restricted = [x for x in xls.sheet_names if x not in perf]
    return {"years": years, "perf_sheets": perf, "restricted_sheets": restricted,
            "hidden_sheets": hidden, "warnings": warns}, None

def _enb_item_data(yd, item):
    """從某年度資料取出頁面要的那一份：unit／plant 回傳 dict，mixer／grinder 回傳設備子表 dict"""
    if not yd:
        return None
    if item == "unit":
        return yd.get("monthly_unit")
    if item == "plant":
        return yd.get("plant")
    kw = ENB_EQ_KEYWORD[item]
    return next((e for e in (yd.get("equipment") or []) if kw in str(e.get("title", ""))), None)

def enb_years_for(item):
    yrs = st.session_state.get("enb", {}).get("years", {})
    return sorted([y for y, yd in yrs.items() if _enb_item_data(yd, item)], reverse=True)

def _enb_migrate(data):
    """舊版單一年度存檔（monthly_unit／plant／equipment 在最上層）→ 多年度格式。
    舊資料是當時最新的 2025 年績效分頁同步來的，所以放在 2025 年（上傳新的 Excel 後會被正式資料取代）。"""
    if not data:
        return None
    if "years" in data:
        data.setdefault("files", [])
        return data
    yd = {k: data[k] for k in ("monthly_unit", "plant", "equipment") if data.get(k)}
    return {"v": 2, "years": {"2025": yd} if yd else {}, "files": [], "migrated_from_legacy": True}

# ─────────────────────────────────────────────────────────────────────────────
# 3-2. Supabase 雲端同步（取代/輔助本地 JSON 檔案，解決 Streamlit Cloud
#      重新部署後資料被清空的問題）
#      設計原則：
#      - 完全「選用」：沒有在 Streamlit Secrets 設定 SUPABASE_URL／
#        SUPABASE_SERVICE_KEY 的話，以下所有函式都會安靜地回傳失敗，
#        程式會自動退回原本的本地 JSON 檔案，不會讓 app 壞掉。
#      - 用 service_role 金鑰連線（在伺服器端執行，不會外流到瀏覽器），
#        所以資料表的 Row Level Security 直接關閉，權限控管交給
#        app.py 自己的管理員密碼機制。
#      - 照片不存進資料庫欄位（會讓資料庫肥大、逼近 500MB 上限），
#        而是上傳到 Supabase Storage 的 equipment-photos bucket，
#        資料庫欄位只存檔案路徑。
# ─────────────────────────────────────────────────────────────────────────────
_SUPABASE_CLIENT = None
_SUPABASE_TRIED = False
_SUPABASE_FAST_CLIENT = None
_SUPABASE_FAST_TRIED = False
_SB_FAST_MODE = False      # 啟動載入資料期間為 True：改用「短逾時」的連線，連不上就快速放棄
_SB_FAST_DEAD = False      # 啟動前的快速檢查發現雲端連不上：啟動期間不再嘗試任何 Supabase 請求
SB_STARTUP_TIMEOUT_S = 10  # 啟動載入時每個請求最多等幾秒

def get_supabase_client():
    """回傳 Supabase client；沒有設定 Secrets 或連線失敗就回傳 None
    （呼叫端要自己處理 None 的情況，退回本地檔案）。同一次執行只嘗試建立一次連線。
    啟動載入期間（_SB_FAST_MODE）回傳短逾時的連線，避免 Supabase 暫停或網路不通時畫面空白卡很久；
    上傳、下載按鈕、補回照片等平常操作維持原本的連線與等待時間，不會誤判逾時。"""
    global _SUPABASE_CLIENT, _SUPABASE_TRIED, _SUPABASE_FAST_CLIENT, _SUPABASE_FAST_TRIED
    if _SB_FAST_MODE:
        if _SB_FAST_DEAD:
            return None
        if _SUPABASE_FAST_TRIED:
            return _SUPABASE_FAST_CLIENT
        _SUPABASE_FAST_TRIED = True
        try:
            url = st.secrets["SUPABASE_URL"]
            key = st.secrets["SUPABASE_SERVICE_KEY"]
            from supabase import create_client, ClientOptions
            try:
                _SUPABASE_FAST_CLIENT = create_client(url, key, options=ClientOptions(
                    postgrest_client_timeout=SB_STARTUP_TIMEOUT_S, storage_client_timeout=SB_STARTUP_TIMEOUT_S))
            except TypeError:   # supabase 套件版本不支援這些參數：退回一般連線，功能不受影響
                _SUPABASE_FAST_CLIENT = create_client(url, key)
        except Exception:
            _SUPABASE_FAST_CLIENT = None
        return _SUPABASE_FAST_CLIENT
    if _SUPABASE_TRIED:
        return _SUPABASE_CLIENT
    _SUPABASE_TRIED = True
    try:
        url = st.secrets["SUPABASE_URL"]
        key = st.secrets["SUPABASE_SERVICE_KEY"]
        from supabase import create_client
        _SUPABASE_CLIENT = create_client(url, key)
    except Exception:
        _SUPABASE_CLIENT = None
    return _SUPABASE_CLIENT

def _sb_preflight():
    """啟動前先用一個很小的請求確認雲端連得上（最多等 SB_STARTUP_TIMEOUT_S 秒）。
    回傳 None＝正常或根本沒設定 Supabase；否則回傳錯誤說明。
    這樣連不上時只等一次逾時，不用讓版面設定、設備資料、三項能源基線的下載各等一次。"""
    sb = get_supabase_client()
    if not sb:
        return None
    try:
        sb.table("equipment").select("id").limit(1).execute()
        return None
    except Exception as e:
        return f"{type(e).__name__}：{str(e)[:120]}"

SUPABASE_PHOTO_BUCKET = "equipment-photos"

def _photo_key(code, suffix):
    """Storage 裡的照片檔名。
    Supabase Storage 不接受含中文（非 ASCII）或特殊符號的檔名，會回「Invalid key」而上傳失敗；
    舊版程式把這個錯誤吞掉，資料表的照片路徑就被寫成空白，重新部署後照片就不見了。
    所以：只由英數字與 . _ - 組成的編號，沿用原本的檔名（既有的雲端檔案不受影響）；
    含中文或其他符號的編號，改用編號的 UTF-8 十六進位碼：u_<hex>_appearance.jpg。"""
    code = str(code)
    base = code if re.fullmatch(r"[A-Za-z0-9._-]+", code) else "u_" + code.encode("utf-8").hex()
    return f"{base}_{suffix}.jpg"

def _sb_upload_photo_ex(sb, b64_str, path):
    """把 base64 照片上傳到 Storage，回傳 (存進資料庫欄位用的路徑, 錯誤訊息)；沒有照片回傳 (None, None)。"""
    if not b64_str:
        return None, None
    try:
        raw = base64.b64decode(b64_str)
        sb.storage.from_(SUPABASE_PHOTO_BUCKET).upload(
            path, raw, {"content-type": "image/jpeg", "upsert": "true"}
        )
        return path, None
    except Exception as e:
        return None, f"{type(e).__name__}: {str(e)[:100]}"

def _sb_upload_photo(sb, b64_str, path):
    """（相容舊呼叫）只回傳路徑，失敗時為 None；需要知道失敗原因請用 _sb_upload_photo_ex"""
    return _sb_upload_photo_ex(sb, b64_str, path)[0]

def _sb_delete_photo(sb, path):
    """從 Storage 刪除一張照片檔。檔案不存在或失敗都安靜略過，回傳是否成功。
    移除照片時一併刪掉雲端檔案，否則「從 Storage 依檔名補回照片」會把它又補回來。"""
    try:
        sb.storage.from_(SUPABASE_PHOTO_BUCKET).remove([path])
        return True
    except Exception:
        return False

def _sb_download_photo(sb, path):
    """從 Storage 下載照片，回傳 base64 字串；找不到就回傳 None"""
    if not path:
        return None
    try:
        raw = sb.storage.from_(SUPABASE_PHOTO_BUCKET).download(path)
        return base64.b64encode(raw).decode()
    except Exception:
        return None

# ── 設備盤查資料（equipment 資料表） ────────────────────────────────────────
def _sync_sigs(records):
    """設備清單的「同步簽名」：每台設備一個簽名（只含上傳會寫進雲端的欄位與三張照片），
    用來和「上次與雲端同步時」的簽名比對，算出有幾項修改尚未上傳。照片用 hash 比對，不逐字比較。"""
    from collections import Counter
    fields = ("系統別", "設備名稱", "設備編號", "設備型式", "設備部門", "所在棟別", "所在樓層", "消耗功率(kW)", "設備數量",
              "負載率", "運轉時數(hr/年)", "設備年份", "使用年數", "自評重大性", "設備管理者", "外包商承攬商", "相關變數",
              "能效改善頻率", "改善執行難易度", "消耗功率算式", "運轉時數算式")
    def _n(v):
        if v is None or v == "":
            return ""
        try:
            return f"{float(v):g}"           # 2 與 2.0 視為相同
        except (TypeError, ValueError):
            return " ".join(str(v).split())
    sigs = Counter()
    for r in records:
        photos = tuple(hash(r.get(k)) if r.get(k) else 0 for k in ("外觀照片", "銘牌照片", "銘牌照片2"))
        sigs[tuple(_n(r.get(k)) for k in fields) + photos] += 1
    return sigs

def _pending_changes(records, synced):
    """目前畫面與上次雲端同步相比，有幾項設備被新增、修改或刪除；沒有同步基準時回傳 None"""
    if synced is None:
        return None
    cur = _sync_sigs(records)
    return max(sum((cur - synced).values()), sum((synced - cur).values()))

def verify_cloud_photos(sb, records):
    """上傳完成後回雲端核對照片：資料表的照片路徑 ＋ Storage 裡的檔案是否都真的存在。
    以「畫面上有照片」與「雲端資料表有路徑」的聯集為準，逐張檢查。
    回傳 {"confirmed": 已確認張數, "missing": [(設備, 照片, 原因)], "error": 錯誤訊息或 None}；只檢查檔案存不存在，不下載、不檢查內容。"""
    try:
        rows = sb.table("equipment").select(
            "equipment_code,appearance_photo_path,nameplate_photo_path,nameplate_photo_path2").execute().data or []
        by_code = {}
        for o in rows:
            by_code.setdefault(o.get("equipment_code"), o)
        names, offset = set(), 0
        while True:
            batch = sb.storage.from_(SUPABASE_PHOTO_BUCKET).list("", {"limit": 1000, "offset": offset}) or []
            names.update(x.get("name") for x in batch if x.get("name"))
            if len(batch) < 1000:
                break
            offset += 1000
        cols = (("外觀照片", "appearance_photo_path"), ("銘牌照片", "nameplate_photo_path"),
                ("銘牌照片2", "nameplate_photo_path2"))
        confirmed, missing = 0, []
        for i, rec in enumerate(records):
            code = str(rec.get("設備編號") or f"NOID_{i}").strip() or f"NOID_{i}"
            row = by_code.get(code) or {}
            label = f"{' '.join(str(rec.get('設備名稱') or '').split())}（{code}）"
            for field, col in cols:
                path = row.get(col)
                if not rec.get(field) and not path:
                    continue
                if path and path in names:
                    confirmed += 1
                else:
                    missing.append((label, field, "雲端資料表沒有這張照片的路徑" if not path else "Storage 裡找不到這個檔案"))
        return {"confirmed": confirmed, "missing": missing, "error": None}
    except Exception as e:
        return {"confirmed": 0, "missing": [], "error": f"{type(e).__name__}: {str(e)[:100]}"}

def precheck_push_equipment(records):
    """上傳前比對（v3.7）：先向雲端查目前的設備與照片數，再依上傳規則推算「上傳後」雲端會有幾台、幾張照片。
    回傳 (結果, 錯誤)；錯誤不是 None 代表雲端查不到（連線異常），此時不應上傳。
    推算規則與 push_equipment_to_supabase 相同：畫面有照片、或雲端同編號已有照片路徑，上傳後都算有照片
    （畫面缺照片時會保留雲端路徑）；雲端有、畫面上沒有這個編號的設備，上傳後會連同照片一起消失。"""
    sb = get_supabase_client()
    if not sb:
        return None, "尚未設定 Supabase 連線資訊（SUPABASE_URL／SUPABASE_SERVICE_KEY）"
    try:
        old = sb.table("equipment").select(
            "equipment_code,equipment_name,appearance_photo_path,nameplate_photo_path,nameplate_photo_path2").execute().data or []
    except Exception as e:
        return None, f"{type(e).__name__}：{str(e)[:120]}"
    cols = (("外觀照片", "appearance_photo_path"), ("銘牌照片", "nameplate_photo_path"), ("銘牌照片2", "nameplate_photo_path2"))
    old_by_code = {}
    for o in old:
        old_by_code.setdefault(o.get("equipment_code"), o)
    cloud = {"設備": len(old), **{f: sum(1 for o in old if o.get(c)) for f, c in cols}}
    after = {"設備": len(records), **{f: 0 for f, _ in cols}}
    loaded = {f: sum(1 for r in records if r.get(f)) for f, _ in cols}      # 目前畫面實際載入的照片
    screen_codes = set()
    for i, rec in enumerate(records):
        code = str(rec.get("設備編號") or f"NOID_{i}").strip() or f"NOID_{i}"
        screen_codes.add(code)
        o = old_by_code.get(code) or {}
        for f, c in cols:
            if rec.get(f) or o.get(c):
                after[f] += 1
    gone = []      # 雲端有、上傳後會消失的設備：(編號, 名稱, [有的照片])
    for o in old:
        if o.get("equipment_code") not in screen_codes:
            gone.append((o.get("equipment_code"), " ".join(str(o.get("equipment_name") or "").split()),
                         [f for f, c in cols if o.get(c)]))
    drops = {k: cloud[k] - after[k] for k in cloud if after[k] < cloud[k]}
    return {"cloud": cloud, "after": after, "loaded": loaded, "drops": drops, "gone": gone}, None

def push_equipment_to_supabase(records, force=False, progress=None):
    """把目前的設備清單（含照片）整批上傳到 Supabase，回傳 (成功與否, 訊息)。
    - 只上傳有變動的照片：上傳前先取得 Storage 的檔案清單（含檔案大小與 ETag＝內容 MD5），
      雲端已有、且內容與畫面上這張完全一樣的照片直接略過；有變動、雲端沒有或雲端檔案不見的才上傳。
      清單取不到、或查不到大小與 ETag（無法確定是否一樣）時，一律重傳，寧可慢也不漏。
      force=True（介面的「強制重傳所有照片」）時不比對，全部重傳。
    - 要上傳的照片用 8 條同時上傳。progress(階段, 已完成, 總數) 讓介面顯示進度。
    - 照片上傳失敗不會被吞掉：訊息會列出哪幾張失敗與原因，失敗的照片保留雲端原本的路徑。
    - 目前畫面沒有某張照片、但雲端已有路徑時，保留雲端的路徑；要真的移除照片請用詳情視窗的「移除照片」。
    - 先寫入新資料、成功後才刪除舊資料；中途失敗會把剛寫入的還原，雲端原有資料維持原樣。
    - 完成後回雲端核對照片是否真的都在（見 verify_cloud_photos）。"""
    import hashlib, time
    from concurrent.futures import ThreadPoolExecutor, as_completed
    t0 = time.perf_counter()
    sb = get_supabase_client()
    if not sb:
        return False, "尚未設定 Supabase 連線資訊（SUPABASE_URL／SUPABASE_SERVICE_KEY）"
    def _prog(stage, done, total):
        if progress:
            try:
                progress(stage, done, total)
            except Exception:
                pass
    photo_cols = (("外觀照片", "appearance", "appearance_photo_path"), ("銘牌照片", "nameplate", "nameplate_photo_path"),
                  ("銘牌照片2", "nameplate2", "nameplate_photo_path2"))
    try:
        _prog("讀取雲端資料表", 0, 1)
        old = sb.table("equipment").select(
            "id,equipment_code,appearance_photo_path,nameplate_photo_path,nameplate_photo_path2").execute().data or []
        old_by_code = {}
        for o in old:
            old_by_code.setdefault(o.get("equipment_code"), o)
        old_ids = [o["id"] for o in old if o.get("id") is not None]

        # ① 雲端 Storage 檔案清單：檔名 → (大小, ETag/MD5)
        _prog("比對雲端照片", 0, 1)
        cloud, list_ok = {}, True
        try:
            offset = 0
            while True:
                batch = sb.storage.from_(SUPABASE_PHOTO_BUCKET).list("", {"limit": 1000, "offset": offset}) or []
                for x in batch:
                    if x.get("name"):
                        meta = x.get("metadata") or {}
                        size = meta.get("size") if meta.get("size") is not None else meta.get("contentLength")
                        etag = str(meta.get("eTag") or "").strip('"')
                        cloud[x["name"]] = (size, etag if re.fullmatch(r"[0-9a-f]{32}", etag) else None)
                if len(batch) < 1000:
                    break
                offset += 1000
        except Exception:
            list_ok = False
        comparable = list_ok and (not cloud or any(v[0] is not None or v[1] for v in cloud.values()))

        # ② 計畫：每個「照片檔」要不要上傳（同一個檔名只處理一次，後面的設備覆蓋前面的，與舊版一致）
        plan, row_info = {}, []
        for i, rec in enumerate(records):
            code = str(rec.get("設備編號") or f"NOID_{i}").strip() or f"NOID_{i}"
            label = f"{' '.join(str(rec.get('設備名稱') or '').split())}（{code}）"
            old_row = old_by_code.get(code) or {}
            ents = []
            for field, suffix, col in photo_cols:
                b64 = rec.get(field)
                key = _photo_key(code, suffix) if b64 else None
                ents.append((field, col, key))
                if b64:
                    plan[key] = {"raw": base64.b64decode(b64), "label": label, "field": field,
                                 "old_path": old_row.get(col)}
            row_info.append((rec, code, label, old_row, ents))
        n_skip = 0
        todo = []
        for key, pl in plan.items():
            same = False
            c = cloud.get(key)
            if not force and comparable and c:
                size, etag = c
                if etag:
                    same = hashlib.md5(pl["raw"]).hexdigest() == etag
                elif size is not None:
                    same = int(size) == len(pl["raw"])
            if same:
                pl["action"] = "skip"; n_skip += 1
            else:
                pl["action"] = "upload"
                pl["repaired"] = bool(pl["old_path"] == key and key not in cloud and list_ok)   # 資料表有路徑、雲端檔案卻不見
                todo.append(key)

        # ③ 8 條同時上傳需要上傳的照片
        results = {}
        total, done = len(todo), 0
        _prog("上傳照片（有變動 %d 張）" % total, 0, total)
        def _up(key):
            try:
                sb.storage.from_(SUPABASE_PHOTO_BUCKET).upload(
                    key, plan[key]["raw"], {"content-type": "image/jpeg", "upsert": "true"})
                return key, None
            except Exception as e:
                return key, f"{type(e).__name__}: {str(e)[:100]}"
        if todo:
            with ThreadPoolExecutor(max_workers=8) as ex:
                for f in as_completed([ex.submit(_up, k) for k in todo]):
                    k, err = f.result()
                    results[k] = err
                    done += 1
                    _prog("上傳照片（有變動 %d 張）" % total, done, total)
        n_up = sum(1 for k, e in results.items() if e is None)
        n_repair = sum(1 for k, e in results.items() if e is None and plan[k].get("repaired"))
        failures = [f"{plan[k]['label']} {plan[k]['field']}：{e}" for k, e in results.items() if e]

        # ④ 組資料表的列：上傳成功或沒變 → 路徑指向檔案；沒有照片或失敗 → 保留雲端原本的路徑
        rows, n_keep = [], 0
        for rec, code, label, old_row, ents in row_info:
            paths = {}
            for field, col, key in ents:
                path = key if (key and (plan[key]["action"] == "skip" or results.get(key) is None)) else None
                if path is None and old_row.get(col):
                    path = old_row.get(col); n_keep += 1
                paths[col] = path
            rows.append({
                "system_name": rec.get("系統別"), "equipment_name": rec.get("設備名稱"),
                "equipment_code": code, "equipment_type": rec.get("設備型式"),
                "department": rec.get("設備部門"), "building": rec.get("所在棟別"),
                "floor": rec.get("所在樓層"), "power_kw": _sf(rec.get("消耗功率(kW)")),
                "quantity": _sf(rec.get("設備數量")), "load_rate": _sf(rec.get("負載率")),
                "operating_hours": _sf(rec.get("運轉時數(hr/年)")),
                "install_year": _si(rec.get("設備年份")), "age_years": _si(rec.get("使用年數")),
                "criticality": _sf(rec.get("自評重大性")), "manager": rec.get("設備管理者"),
                "contractor": rec.get("外包商承攬商"), "related_vars": rec.get("相關變數"),
                "improve_freq": _sf(rec.get("能效改善頻率")), "improve_difficulty": _sf(rec.get("改善執行難易度")),
                "power_expr": rec.get("消耗功率算式") or None, "hours_expr": rec.get("運轉時數算式") or None,
                **paths,
            })

        # 雲端若還沒新增 improve_freq／improve_difficulty 兩欄（SQL 尚未執行），改用舊欄位上傳，不讓整次上傳失敗
        no_improve_cols = False
        try:
            sb.table("equipment").select("improve_freq,improve_difficulty").limit(1).execute()
        except Exception:
            no_improve_cols = True
            for _r in rows:
                _r.pop("improve_freq", None); _r.pop("improve_difficulty", None)
        # v3.9：功率／運轉時數算式兩欄（power_expr、hours_expr）同樣先檢查，雲端還沒有就略過這兩欄
        no_expr_cols = False
        try:
            sb.table("equipment").select("power_expr,hours_expr").limit(1).execute()
        except Exception:
            no_expr_cols = True
            for _r in rows:
                _r.pop("power_expr", None); _r.pop("hours_expr", None)

        _prog("寫入資料表", 0, 1)
        inserted_ids = []
        def _rollback():
            for j in range(0, len(inserted_ids), 100):
                try:
                    sb.table("equipment").delete().in_("id", inserted_ids[j:j+100]).execute()
                except Exception:
                    pass
        try:
            for i in range(0, len(rows), 100):
                res = sb.table("equipment").insert(rows[i:i+100]).execute()
                inserted_ids += [x["id"] for x in (res.data or []) if x.get("id") is not None]
            for j in range(0, len(old_ids), 100):
                sb.table("equipment").delete().in_("id", old_ids[j:j+100]).execute()
        except Exception as e:
            _rollback()
            return False, f"上傳失敗，雲端原有資料維持原樣（沒有被刪除）：{e}"

        if force:
            photo_sum = f"全部重新上傳 {n_up} 張（強制重傳，8 張同時上傳）"
        else:
            photo_sum = f"新上傳 {n_up} 張"
            if n_repair:
                photo_sum += f"（其中 {n_repair} 張是雲端檔案不見，已補傳）"
            photo_sum += f"、雲端已有且沒變 {n_skip} 張（略過）"
        if n_keep:
            photo_sum += f"、沿用雲端原有 {n_keep} 張"
        if failures:
            photo_sum += f"、失敗 {len(failures)} 張"
        msg = f"已上傳 {len(rows)} 筆設備資料到 Supabase；照片：{photo_sum}"
        if no_expr_cols and any(r_.get("消耗功率算式") or r_.get("運轉時數算式") for r_ in records):
            msg += ("\n\n⚠️ 雲端 equipment 資料表還沒有 power_expr、hours_expr 兩欄，功率／運轉時數的「算式」這次沒有存到雲端"
                    "（數值已存）。請到 Supabase 的 SQL Editor 執行新增欄位的 SQL 後，再上傳一次。")
        if no_improve_cols:
            msg += ("\n\n⚠️ 雲端 equipment 資料表還沒有 improve_freq、improve_difficulty 兩欄，"
                    "「能效改善頻率」「改善執行難易度」這次沒有存到雲端。請到 Supabase 的 SQL Editor 執行新增欄位的 SQL 後，再上傳一次。")
        if not force and not comparable and plan:
            msg += "\n（無法取得雲端檔案清單或內容資訊，已全部重傳）"
        if failures:
            msg += (f"\n\n⚠️ 有 {len(failures)} 張照片上傳失敗（資料已儲存，失敗的照片請稍後重新上傳）：\n"
                    + "\n".join(f"- {f}" for f in failures[:8]) + ("\n- …" if len(failures) > 8 else ""))
        # 上傳完回雲端核對：資料表路徑 ＋ Storage 檔案是否真的都在
        _prog("雲端確認", 0, 1)
        v = verify_cloud_photos(sb, records)
        if v["error"]:
            msg += f"\n\n（無法回雲端確認照片：{v['error']}）"
            st.session_state["cloud_verify"] = None
        else:
            n, miss = v["confirmed"], v["missing"]
            st.session_state["cloud_verify"] = {"confirmed": n, "missing": len(miss)}
            if not miss:
                msg += f"\n\n雲端已確認 {n} 張，缺少 0 張"
            else:
                msg += (f"\n\n⚠️ 雲端已確認 {n} 張，缺少 {len(miss)} 張：\n"
                        + "\n".join(f"- {lab} {fld}：{why}" for lab, fld, why in miss[:10])
                        + ("\n- …" if len(miss) > 10 else "")
                        + "\n這些照片在雲端不存在，請重新上傳該台設備的照片後再按一次上傳")
        msg += f"\n花了 {time.perf_counter() - t0:.0f} 秒"
        return True, msg
    except Exception as e:
        return False, f"上傳失敗：{e}"

def pull_equipment_from_supabase():
    """從 Supabase 下載設備清單（含照片），回傳 (records 或 None, 錯誤訊息)"""
    sb = get_supabase_client()
    if not sb:
        return None, "尚未設定 Supabase 連線資訊"
    try:
        resp = sb.table("equipment").select("*").execute()
        rows = resp.data or []
        if not rows:
            return None, "Supabase 的 equipment 資料表目前是空的"
        records = []
        jobs = []      # (第幾筆記錄, 欄位名稱, Storage 路徑)
        photo_cols = (("外觀照片", "appearance_photo_path"), ("銘牌照片", "nameplate_photo_path"),
                      ("銘牌照片2", "nameplate_photo_path2"))
        for i, row in enumerate(rows):
            records.append({
                "系統別": row.get("system_name"), "設備名稱": row.get("equipment_name"),
                "設備編號": row.get("equipment_code"), "設備型式": row.get("equipment_type"),
                "設備部門": row.get("department"), "所在棟別": row.get("building"),
                "所在樓層": row.get("floor"), "消耗功率(kW)": row.get("power_kw"),
                "設備數量": row.get("quantity"), "負載率": row.get("load_rate"),
                "運轉時數(hr/年)": row.get("operating_hours"), "設備年份": row.get("install_year"),
                "使用年數": row.get("age_years"), "自評重大性": row.get("criticality"),
                "設備管理者": row.get("manager"), "外包商承攬商": row.get("contractor"),
                "相關變數": row.get("related_vars"),
                "能效改善頻率": row.get("improve_freq"), "改善執行難易度": row.get("improve_difficulty"),
                "消耗功率算式": row.get("power_expr"), "運轉時數算式": row.get("hours_expr"),
                "外觀照片": None, "銘牌照片": None, "銘牌照片2": None,
            })
            for field, col in photo_cols:
                if row.get(col):
                    jobs.append((i, field, row.get(col)))

        # 照片 8 條同時下載（原本是一張一張依序下載，張數多時很慢）。
        # 連續 3 次遇到逾時或連線錯誤就停止其餘下載，避免連不上時一張張等逾時；
        # 找不到檔案（404）不算連線錯誤，不會中止。
        if jobs:
            import threading
            from concurrent.futures import ThreadPoolExecutor
            stop = threading.Event()
            net_errors = []
            def _fetch(job):
                if stop.is_set():
                    return job, None
                try:
                    raw = sb.storage.from_(SUPABASE_PHOTO_BUCKET).download(job[2])
                    return job, base64.b64encode(raw).decode()
                except Exception as e:
                    name = type(e).__name__
                    if any(k in name for k in ("Timeout", "Connect", "Network", "ReadError", "RemoteProtocol")):
                        net_errors.append(name)
                        if len(net_errors) >= 3:
                            stop.set()
                    return job, None
            with ThreadPoolExecutor(max_workers=8) as ex:
                for (i, field, _path), b64 in ex.map(_fetch, jobs):
                    if b64:
                        records[i][field] = b64
        st.session_state["cloud_photo_missing"] = sum(1 for (i, f, _p) in jobs if not records[i][f])
        return records, None
    except Exception as e:
        return None, f"下載失敗：{e}"

def restore_photos_from_storage(records):
    """依檔名把 Storage 裡的照片補回目前的設備清單（只補「目前沒有照片」的欄位，不覆蓋既有照片）。
    檔名規則與 push_equipment_to_supabase 完全一致（見 _photo_key）：{設備編號}_appearance.jpg／_nameplate.jpg／_nameplate2.jpg；含中文或特殊符號的編號用 u_<hex>_… 檔名。
    不依賴 equipment 資料表，所以即使資料表被清空，只要 Storage 裡還有檔案就救得回來。
    回傳 (各欄位補回張數的 dict，失敗時為 None, 訊息)"""
    sb = get_supabase_client()
    if not sb:
        return None, "尚未設定 Supabase 連線資訊"
    names = set()
    try:
        offset = 0
        while True:
            batch = sb.storage.from_(SUPABASE_PHOTO_BUCKET).list("", {"limit": 1000, "offset": offset})
            if not batch:
                break
            names.update(f.get("name") for f in batch if f.get("name"))
            if len(batch) < 1000:
                break
            offset += 1000
    except Exception as e:
        return None, f"讀取 Storage 檔案清單失敗：{e}"

    jobs = []
    for i, rec in enumerate(records):
        code = str(rec.get("設備編號") or f"NOID_{i}").strip() or f"NOID_{i}"
        for field, suffix in (("外觀照片", "appearance"), ("銘牌照片", "nameplate"), ("銘牌照片2", "nameplate2")):
            fn = _photo_key(code, suffix)
            if not rec.get(field) and fn in names:
                jobs.append((rec, field, fn))

    from concurrent.futures import ThreadPoolExecutor
    def _dl(job):
        return job, _sb_download_photo(sb, job[2])

    counts = {"外觀照片": 0, "銘牌照片": 0, "銘牌照片2": 0}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for (rec, field, _fn), b64 in ex.map(_dl, jobs):
            if b64:
                rec[field] = b64
                counts[field] += 1
    return counts, f"Storage 內共 {len(names)} 個檔案"

# ── 能源基線追蹤－每月單位產量耗能 ──────────────────────────────────────────
def push_enb_monthly_unit_to_supabase(data, year=None):
    sb = get_supabase_client()
    if not sb:
        return False, "尚未設定 Supabase 連線資訊"
    year = year or datetime.now().year
    try:
        rows = []
        for i, m in enumerate(range(1, 13)):
            rows.append({
                "year": year, "month": m,
                "kwh": data["kwh"][i], "production": data["production"][i],
                "std_baseline": data["std"][i], "adj_upper": data["adj_upper"][i],
                "adj_lower": data["adj_lower"][i], "note": data["note"][i],
                "reason": data["reason"][i], "action": data["action"][i],
            })
        sb.table("enb_monthly_unit").upsert(rows, on_conflict="year,month").execute()
        return True, "已上傳「單位產量耗能」到 Supabase"
    except Exception as e:
        return False, f"上傳失敗：{e}"

def pull_enb_monthly_unit_from_supabase(year=None):
    sb = get_supabase_client()
    if not sb:
        return None, "尚未設定 Supabase 連線資訊"
    year = year or datetime.now().year
    try:
        resp = sb.table("enb_monthly_unit").select("*").eq("year", year).order("month").execute()
        rows = resp.data or []
        if not rows:
            return None, f"Supabase 裡找不到 {year} 年的單位產量耗能資料"
        by_month = {r["month"]: r for r in rows}
        data = {"kwh": [], "production": [], "std": [], "adj_upper": [], "adj_lower": [],
                "note": [], "reason": [], "action": []}
        for m in range(1, 13):
            r = by_month.get(m, {})
            data["kwh"].append(r.get("kwh")); data["production"].append(r.get("production"))
            data["std"].append(r.get("std_baseline")); data["adj_upper"].append(r.get("adj_upper"))
            data["adj_lower"].append(r.get("adj_lower")); data["note"].append(r.get("note") or "")
            data["reason"].append(r.get("reason") or ""); data["action"].append(r.get("action") or "")
        return data, None
    except Exception as e:
        return None, f"下載失敗：{e}"

# ── 能源基線追蹤－整廠用電量 ────────────────────────────────────────────────
def push_enb_plant_to_supabase(data, year=None):
    sb = get_supabase_client()
    if not sb:
        return False, "尚未設定 Supabase 連線資訊"
    year = year or datetime.now().year
    try:
        rows = []
        for i, m in enumerate(range(1, 13)):
            rows.append({
                "year": year, "month": m,
                "actual_kwh": data["actual"][i], "baseline_prev_kwh": data["baseline_prev"][i],
                "adj_upper": data["adj_upper"][i], "adj_lower": data["adj_lower"][i],
                "reason": data["reason"][i], "action": data["action"][i],
            })
        sb.table("enb_plant").upsert(rows, on_conflict="year,month").execute()
        return True, "已上傳「整廠用電量」到 Supabase"
    except Exception as e:
        return False, f"上傳失敗：{e}"

def pull_enb_plant_from_supabase(year=None):
    sb = get_supabase_client()
    if not sb:
        return None, "尚未設定 Supabase 連線資訊"
    year = year or datetime.now().year
    try:
        resp = sb.table("enb_plant").select("*").eq("year", year).order("month").execute()
        rows = resp.data or []
        if not rows:
            return None, f"Supabase 裡找不到 {year} 年的整廠用電量資料"
        by_month = {r["month"]: r for r in rows}
        data = {"actual": [], "baseline_prev": [], "adj_upper": [], "adj_lower": [],
                "reason": [], "action": []}
        for m in range(1, 13):
            r = by_month.get(m, {})
            data["actual"].append(r.get("actual_kwh")); data["baseline_prev"].append(r.get("baseline_prev_kwh"))
            data["adj_upper"].append(r.get("adj_upper")); data["adj_lower"].append(r.get("adj_lower"))
            data["reason"].append(r.get("reason") or ""); data["action"].append(r.get("action") or "")
        return data, None
    except Exception as e:
        return None, f"下載失敗：{e}"

# ── 能源基線追蹤－重大能源使用設備（動態子表） ──────────────────────────────
def push_enb_equipment_to_supabase(equipment_list):
    sb = get_supabase_client()
    if not sb:
        return False, "尚未設定 Supabase 連線資訊"
    try:
        rows = []
        for eq in equipment_list:
            diff = eq.get("diff", {})
            for i, m in enumerate(eq["months"]):
                d = diff.get(m, {}) if isinstance(diff, dict) else diff.get(str(m), {})
                rows.append({
                    "title": eq["title"], "numerator_label": eq["numerator_label"],
                    "denominator_label": eq["denominator_label"], "month": m,
                    "numerator": eq["numerator"][i], "denominator": eq["denominator"][i],
                    "std_baseline": eq["std"][i], "adj_upper": eq["adj_upper"][i],
                    "adj_lower": eq["adj_lower"][i],
                    "reason": d.get("reason", ""), "action": d.get("action", ""),
                })
        if not rows:
            return False, "目前沒有重大設備子表資料可以上傳"
        sb.table("enb_equipment").delete().neq("id", -1).execute()
        batch = 200
        for i in range(0, len(rows), batch):
            sb.table("enb_equipment").insert(rows[i:i+batch]).execute()
        return True, f"已上傳 {len(equipment_list)} 組子表到 Supabase"
    except Exception as e:
        return False, f"上傳失敗：{e}"

def pull_enb_equipment_from_supabase():
    sb = get_supabase_client()
    if not sb:
        return None, "尚未設定 Supabase 連線資訊"
    try:
        resp = sb.table("enb_equipment").select("*").order("title").order("month").execute()
        rows = resp.data or []
        if not rows:
            return None, "Supabase 的 enb_equipment 資料表目前是空的"
        grouped = {}
        for r in rows:
            grouped.setdefault(r["title"], []).append(r)
        equipment_list = []
        for title, rlist in grouped.items():
            rlist.sort(key=lambda x: x["month"])
            equipment_list.append({
                "title": title,
                "numerator_label": rlist[0].get("numerator_label"),
                "denominator_label": rlist[0].get("denominator_label"),
                "months": [r["month"] for r in rlist],
                "numerator": [r.get("numerator") for r in rlist],
                "denominator": [r.get("denominator") for r in rlist],
                "std": [r.get("std_baseline") for r in rlist],
                "adj_upper": [r.get("adj_upper") for r in rlist],
                "adj_lower": [r.get("adj_lower") for r in rlist],
                "diff": {r["month"]: {"reason": r.get("reason", ""), "action": r.get("action", "")} for r in rlist},
            })
        return equipment_list, None
    except Exception as e:
        return None, f"下載失敗：{e}"

# ── 版面格式設定（單一列） ──────────────────────────────────────────────────
def push_layout_to_supabase(settings):
    sb = get_supabase_client()
    if not sb:
        return False
    try:
        sb.table("layout_settings").upsert({"id": 1, "settings": settings}, on_conflict="id").execute()
        return True
    except Exception:
        return False

def pull_layout_from_supabase():
    sb = get_supabase_client()
    if not sb:
        return None
    try:
        resp = sb.table("layout_settings").select("*").eq("id", 1).execute()
        if resp.data:
            return resp.data[0].get("settings")
    except Exception:
        pass
    return None

# ── 操作日誌 ────────────────────────────────────────────────────────────────
def push_activity_log_entry_to_supabase(action, detail):
    sb = get_supabase_client()
    if not sb:
        return
    try:
        sb.table("activity_log").insert({"action": action, "detail": detail}).execute()
    except Exception:
        pass

def pull_activity_log_from_supabase(limit=500):
    sb = get_supabase_client()
    if not sb:
        return None
    try:
        resp = (sb.table("activity_log").select("*")
                .order("logged_at", desc=True).limit(limit).execute())
        logs = [{"time": r.get("logged_at"), "action": r.get("action"), "detail": r.get("detail")}
                for r in (resp.data or [])]
        return logs[::-1]
    except Exception:
        return None

# ─────────────────────────────────────────────────────────────────────────────
# 4. 持久化
# ─────────────────────────────────────────────────────────────────────────────
def load_json():
    if os.path.exists(DB_JSON):
        try:
            with open(DB_JSON, "r", encoding="utf-8") as f:
                return json.load(f)
        except:
            pass
    return None

def save_json(data, mark_dirty=True):
    """寫入伺服器上的共用存檔。mark_dirty=True（預設，編輯、合併、還原等）代表這份存檔和雲端不同、尚未上傳；
    從雲端下載或上傳成功後寫入時傳 False，存檔仍視為與雲端同一版。"""
    with open(DB_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, default=str)
    if mark_dirty:
        _m = load_equip_meta()
        _m["dirty"] = True
        _m["dirty_at"] = datetime.now().strftime("%m/%d %H:%M")
        _write_equip_meta(_m)

# ── 雲端版本號（v3.7）：每個人開網頁時先核對「本地存檔是不是雲端最新版」，不同才下載 ──
# 雲端：app_meta 資料表（key='equip_version'）的 value，每次上傳設備資料成功後更新
#   （layout_settings 有 CHECK (id = 1) 只能一列，不能拿來放；app_meta 需先在 SQL Editor 建立，見規格書）
# 本地：EQUIP_META_JSON 記錄本地存檔對應的雲端版本與是否有未上傳的修改（dirty）
# 本地存檔的照片沒有完整下載時，不記錄版本（version=None）→ 下一個開網頁的人會重新從雲端下載完整資料
EQUIP_META_JSON = "equipment_db_meta.json"

def load_equip_meta():
    try:
        with open(EQUIP_META_JSON, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}

def _write_equip_meta(m):
    try:
        with open(EQUIP_META_JSON, "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False)
    except Exception:
        pass

def save_equip_meta(version):
    """本地存檔剛和雲端同步（下載或上傳成功）：記下對應的雲端版本，並清除未上傳標記"""
    _write_equip_meta({"version": version, "dirty": False})

def get_cloud_equip_version():
    """回傳 (版本字串, 錯誤)。沒設定 Supabase → (None, None)；雲端還沒有版本號 → ("", None)；連線失敗 → (None, 錯誤)"""
    sb = get_supabase_client()
    if not sb:
        return None, None
    try:
        rows = sb.table("app_meta").select("value").eq("key", "equip_version").execute().data or []
        return (str(rows[0].get("value") or "") if rows else ""), None
    except Exception as e:
        msg = str(e)
        if "app_meta" in msg and ("PGRST205" in msg or "does not exist" in msg or "Could not find" in msg or "42P01" in msg):
            return "", None          # 還沒建立 app_meta 資料表：視為「雲端還沒有版本號」，不當成連線失敗
        return None, f"{type(e).__name__}：{msg[:120]}"

def set_cloud_equip_version(version):
    """回傳 (成功與否, 錯誤訊息)"""
    sb = get_supabase_client()
    if not sb:
        return False, "尚未設定 Supabase"
    try:
        sb.table("app_meta").upsert({"key": "equip_version", "value": version,
                                     "updated_at": datetime.now().isoformat()}, on_conflict="key").execute()
        return True, None
    except Exception as e:
        return False, f"{type(e).__name__}：{str(e)[:150]}"

def _photos_complete():
    """最近一次從雲端下載，照片是否全部下載成功"""
    return not st.session_state.get("cloud_photo_missing")

def _new_equip_version():
    return datetime.now().strftime("%Y%m%d%H%M%S") + "-" + os.urandom(2).hex()

def _fmt_equip_version(v):
    """20261113052301-ab12 → 11/13 05:23"""
    v = str(v or "")
    return f"{v[4:6]}/{v[6:8]} {v[8:10]}:{v[10:12]}" if len(v) >= 12 and v[:12].isdigit() else ""

# ─────────────────────────────────────────────────────────────────────────────
# 3-0. 版面格式設定與操作日誌持久化
# ─────────────────────────────────────────────────────────────────────────────
def load_layout():
    if os.path.exists(LAYOUT_JSON):
        try:
            with open(LAYOUT_JSON, "r", encoding="utf-8") as f:
                return json.load(f)
        except:
            pass
    return None

def save_layout(data):
    try:
        with open(LAYOUT_JSON, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass
    push_layout_to_supabase(data)   # 有設定 Supabase 就順便同步；沒設定會安靜地跳過

def log_activity(action, detail=""):
    """記錄一筆操作日誌（誰／何時／做了什麼），存到本地 JSON，並在有設定 Supabase 時
    也順便寫一份過去，這樣重新部署後操作歷史也不會不見。
    因為系統目前是共用管理員密碼、沒有個人帳號，"操作者"暫時只能記錄為「管理員」，
    未來若改成個人帳密登入，可以在這裡換成實際使用者名稱。"""
    try:
        logs = []
        if os.path.exists(ACTIVITY_LOG_JSON):
            with open(ACTIVITY_LOG_JSON, "r", encoding="utf-8") as f:
                logs = json.load(f)
        logs.append({
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "action": action,
            "detail": detail,
        })
        logs = logs[-500:]   # 只保留最近 500 筆，避免檔案無限成長
        with open(ACTIVITY_LOG_JSON, "w", encoding="utf-8") as f:
            json.dump(logs, f, ensure_ascii=False)
    except Exception:
        pass
    push_activity_log_entry_to_supabase(action, detail)   # 有設定 Supabase 就順便同步

def load_activity_log():
    if os.path.exists(ACTIVITY_LOG_JSON):
        try:
            with open(ACTIVITY_LOG_JSON, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    from_supabase = pull_activity_log_from_supabase()
    return from_supabase if from_supabase else []

# ─────────────────────────────────────────────────────────────────────────────
# 3-1. 能源基線追蹤（EnB）持久化
# ─────────────────────────────────────────────────────────────────────────────
def load_enb():
    if os.path.exists(ENB_JSON):
        try:
            with open(ENB_JSON, "r", encoding="utf-8") as f:
                return json.load(f)
        except:
            pass
    return None

def save_enb(data):
    """v3.8：多年度能源基線資料存本地 enb_data.json，並整份同步到雲端 app_meta（key＝enb_data）。
    舊版的 enb_monthly_unit／enb_plant／enb_equipment 資料表只有單一年度，不再寫入（保留供舊資料讀取）。"""
    with open(ENB_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, default=str)
    if "years" in data:
        _enb_push_cloud(data)
        return
    # （以下為舊版單一年度格式的同步，只在資料尚未轉成多年度格式時使用）
    # 這裡原本漏掉這一步：使用者在網頁表單手動編輯 EnB 資料按「儲存」後，
    # 只會存進本機的 enb_data.json，並不會自動同步到 Supabase；
    # 如果之後重新部署，這些手動編輯的內容就會遺失（要等下次手動點同步按鈕才找得回來，
    # 但那個按鈕是從 Excel 讀取，不是讀回你剛剛手動編輯的內容）。加上這幾行之後，
    # 只要手動編輯後按儲存，就會跟等版面設定一樣自動備份到 Supabase，不用另外記得點同步。
    try:
        if data.get("monthly_unit"):
            push_enb_monthly_unit_to_supabase(data["monthly_unit"])
        if data.get("plant"):
            push_enb_plant_to_supabase(data["plant"])
        if data.get("equipment"):
            push_enb_equipment_to_supabase(data["equipment"])
    except Exception:
        pass

def _enb_push_cloud(data):
    sb = get_supabase_client()
    if not sb:
        return False, "尚未設定 Supabase"
    try:
        sb.table("app_meta").upsert({"key": "enb_data", "value": json.dumps(data, ensure_ascii=False, default=str),
                                     "updated_at": datetime.now().isoformat()}, on_conflict="key").execute()
        return True, None
    except Exception as e:
        return False, f"{type(e).__name__}：{str(e)[:150]}"

def _enb_pull_cloud():
    sb = get_supabase_client()
    if not sb:
        return None
    try:
        rows = sb.table("app_meta").select("value").eq("key", "enb_data").execute().data or []
        return json.loads(rows[0]["value"]) if rows and rows[0].get("value") else None
    except Exception:
        return None

# ── 年度用電（v3.10，儀表板用）：從評估表「表8.用電度數統計」匯入各年度、各廠區每月用電 ──
# 資料格式：{"years": {"2025": {"plants": {"一二廠": [12 個月 kWh], ...}, "months": 12}}, "floor_area": 12378.27,
#            "updated_at": "...", "source": "檔名"}
# 存本地 plant_power.json，並整份同步到雲端 app_meta（key＝plant_power；app_meta 本來就是 key／value，不用新增資料表）。
PLANT_POWER_JSON = "plant_power.json"

def load_plant_power():
    """順序：本地存檔 → 雲端 app_meta（plant_power）→ None（沒匯入過，儀表板維持原本畫面）"""
    if os.path.exists(PLANT_POWER_JSON):
        try:
            with open(PLANT_POWER_JSON, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    sb = get_supabase_client()
    if sb:
        try:
            rows = sb.table("app_meta").select("value").eq("key", "plant_power").execute().data or []
            if rows and rows[0].get("value"):
                data = json.loads(rows[0]["value"])
                try:
                    with open(PLANT_POWER_JSON, "w", encoding="utf-8") as f:
                        json.dump(data, f, ensure_ascii=False)
                except Exception:
                    pass
                return data
        except Exception:
            pass
    return None

def save_plant_power(data):
    """存本地並同步雲端，回傳 (是否已存到雲端, 錯誤訊息)"""
    with open(PLANT_POWER_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    sb = get_supabase_client()
    if not sb:
        return False, "尚未設定 Supabase"
    try:
        sb.table("app_meta").upsert({"key": "plant_power", "value": json.dumps(data, ensure_ascii=False),
                                     "updated_at": datetime.now().isoformat()}, on_conflict="key").execute()
        return True, None
    except Exception as e:
        return False, f"{type(e).__name__}：{str(e)[:150]}"

def parse_plant_power_workbook(file_bytes):
    """讀評估表 Excel：「用電度數統計」工作表 → 各年度、各廠區每月實際用電（台電端用電＋太陽能發電－太陽能售電）；
    「基本資料表」→ 樓地板面積（取該列最右邊的數字）。不靠固定儲存格位置：
    年度區塊以「XXXX年全廠用電量」標題分段，欄位以表頭列的「廠別」「用電來源」「XXXX/N月」文字找。
    「全廠實際用電」「全廠每月總和」等小計列不讀，避免重複計算。回傳 (結果 dict, 錯誤訊息)。"""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(BytesIO(file_bytes), data_only=True, read_only=True)
    except Exception as e:
        return None, f"無法開啟 Excel：{type(e).__name__}"
    sh = next((n for n in wb.sheetnames if "用電度數統計" in n), None)
    if not sh:
        return None, "找不到「用電度數統計」工作表（評估表的表8）"
    _num = lambda v: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0
    years, warns = {}, []
    yr, cols, plant = None, None, None
    for row in wb[sh].iter_rows(values_only=True):
        cells = [("" if c is None else str(c).strip()) for c in row]
        _t = next((c for c in cells if re.fullmatch(r"\d{4}年全廠用電量", c.replace(" ", ""))), None)
        if _t:                                            # 新的年度區塊
            yr, cols, plant = _t[:4], None, None
            years[yr] = {}
            continue
        if yr is None:
            continue
        if "廠別" in cells and "用電來源" in cells:       # 表頭列：記下欄位位置
            mcol = {}
            for i, c in enumerate(cells):
                m = re.fullmatch(r"(\d{4})/(\d{1,2})月", c.replace(" ", ""))
                if m and 1 <= int(m.group(2)) <= 12:
                    mcol[int(m.group(2))] = i
            cols = {"plant": cells.index("廠別"), "src": cells.index("用電來源"), "m": mcol}
            continue
        if not cols:
            continue
        _p, _s = cells[cols["plant"]], cells[cols["src"]]
        if _p:
            plant = _p
        sign = {"台電端用電": 1, "太陽能發電": 1, "太陽能售電": -1}.get(_s)
        if not plant or sign is None:
            continue
        arr = years[yr].setdefault(plant, [0.0] * 12)
        for mo, ci in cols["m"].items():
            arr[mo - 1] += sign * _num(row[ci] if ci < len(row) else None)
    out = {}
    for y, plants in years.items():
        if not plants:
            continue
        tot = [sum(v[i] for v in plants.values()) for i in range(12)]
        months = max([i + 1 for i in range(12) if tot[i] > 0], default=0)
        if months == 0:
            continue
        out[y] = {"plants": {p: [round(v, 2) for v in arr] for p, arr in plants.items()}, "months": months}
        if months < 12:
            warns.append(f"{y} 年只有 1–{months} 月的資料（年度進行中）")
    if not out:
        return None, "「用電度數統計」裡讀不到任何年度的用電數字"
    floor = None
    bs = next((n for n in wb.sheetnames if "基本資料表" in n), None)
    if bs:
        for row in wb[bs].iter_rows(values_only=True):
            if any(isinstance(c, str) and "樓地板面積" in c and "平方公尺" in c for c in row):
                nums = [c for c in row if isinstance(c, (int, float)) and not isinstance(c, bool) and c > 0]
                if nums:
                    floor = float(nums[-1])
                break
    if floor is None:
        warns.append("基本資料表裡找不到樓地板面積，EUI 會沿用程式內的 12,378.27 ㎡")
    # v3.10：各項能源耗能（kWh）— 每張「表5、XXXX年各系統耗能佔比分析(電力)」右邊的「各項能源耗能占比」區塊：
    # 找到「能源來源」表頭後，往下讀「汽油／柴油／外購電力…」與其右邊一格（能耗評估 kWh）。不靠固定儲存格位置。
    energy = {}
    for n in wb.sheetnames:
        m = re.search(r"(\d{4})年各系統耗能佔比分析", n)
        if not m or "電力" not in n:
            continue
        ey, hdr = m.group(1), None
        for row in wb[n].iter_rows(values_only=True):
            cells = [("" if c is None else str(c).strip()) for c in row]
            if hdr is None:
                if "能源來源" in cells:
                    hdr = cells.index("能源來源")
                continue
            lab = cells[hdr] if hdr < len(cells) else ""
            val = row[hdr + 1] if hdr + 1 < len(row) else None
            if not lab:
                if energy.get(ey):
                    break
                continue
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                energy.setdefault(ey, {})[lab] = float(val)
    for _y in out:
        if _y not in energy:
            warns.append(f"{_y} 年沒有「表5」的各項能源耗能資料，儀表板會顯示「尚無能源使用數據」")
    return {"years": out, "floor_area": floor, "energy": energy, "warnings": warns}, None

# ── 原始 Excel 保存（v3.8）：原封不動存到 Supabase Storage 私有空間 enb-files，下載時送出同一份檔案並比對 MD5 ──
ENB_BUCKET = "enb-files"
ENB_LOCAL_DIR = "enb_files"

def enb_store_file(file_bytes, orig_name, prefix=""):
    """保存原始檔，回傳 (版本資訊 dict, 錯誤)。Storage 檔名只用英數字（Supabase 不接受中文檔名），原始檔名記在版本資訊裡。"""
    md5 = hashlib.md5(file_bytes).hexdigest()
    key = f"{prefix}{datetime.now().strftime('%Y%m%d_%H%M%S')}_{md5[:8]}.xlsx"
    meta = {"key": key, "name": orig_name, "size": len(file_bytes), "md5": md5,
            "uploaded_at": datetime.now().strftime("%Y-%m-%d %H:%M"), "where": "local"}
    try:
        os.makedirs(ENB_LOCAL_DIR, exist_ok=True)
        with open(os.path.join(ENB_LOCAL_DIR, key), "wb") as f:
            f.write(file_bytes)
    except Exception:
        pass
    sb = get_supabase_client()
    if not sb:
        return meta, None          # 沒設定 Supabase（本機執行）：只存本地
    try:
        try:
            sb.storage.create_bucket(ENB_BUCKET, options={"public": False})
        except Exception:
            pass                   # 已存在
        sb.storage.from_(ENB_BUCKET).upload(
            key, file_bytes,
            {"content-type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "upsert": "true"})
        meta["where"] = "cloud"
        return meta, None
    except Exception as e:
        return None, f"原始檔存到雲端失敗：{type(e).__name__}：{str(e)[:150]}"

def enb_delete_file(meta):
    """刪除一個原始檔版本：雲端 Storage 檔案＋本機副本。回傳錯誤（None＝成功）"""
    try:
        lp = os.path.join(ENB_LOCAL_DIR, meta["key"])
        if os.path.exists(lp):
            os.remove(lp)
    except Exception:
        pass
    sb = get_supabase_client()
    if not sb or meta.get("where") != "cloud":
        return None
    try:
        sb.storage.from_(ENB_BUCKET).remove([meta["key"]])
        return None
    except Exception as e:
        return f"刪除雲端檔案失敗：{type(e).__name__}：{str(e)[:150]}"

def _ver_delete_ui(meta, is_latest, files, save_fn, label, key_sfx):
    """原始檔版本的刪除鍵（v3.8，選項 A）：修改模式才顯示；最新版本不能刪；按了要再確認一次。
    刪除成功回傳 True（呼叫端 rerun）"""
    if not st.session_state.get("edit_mode"):
        return False
    if is_latest:
        st.button("🗑️ 刪除", disabled=True, use_container_width=True, key=f"vdel_{key_sfx}",
                  help="最新版本是目前網頁使用中的資料來源，不能刪除")
        return False
    ck = "ver_del_confirm"
    if st.session_state.get(ck) != meta["key"]:
        if st.button("🗑️ 刪除", use_container_width=True, key=f"vdel_{key_sfx}"):
            st.session_state[ck] = meta["key"]
            st.rerun()
        return False
    st.warning(f"確定要刪除 {meta['uploaded_at']} 上傳的「{meta['name']}」？刪除後無法復原。")
    b1, b2 = st.columns(2)
    if b1.button("確定刪除", type="primary", use_container_width=True, key=f"vdel_ok_{key_sfx}"):
        err = enb_delete_file(meta)
        if err:
            st.error(f"❌ {err}")
            return False
        files[:] = [f for f in files if f.get("key") != meta["key"]]
        save_fn()
        if (st.session_state.get("enb_raw") or {}).get("key") == meta["key"]:
            st.session_state.pop("enb_raw", None)
        st.session_state.pop(ck, None)
        log_activity(f"{label}原始檔刪除", f"{meta['name']}（上傳於 {meta['uploaded_at']}，MD5 {meta['md5'][:12]}）")
        return True
    if b2.button("取消", use_container_width=True, key=f"vdel_no_{key_sfx}"):
        st.session_state.pop(ck, None)
        st.rerun()
    return False

def enb_fetch_file(meta):
    """取回原始檔，回傳 (bytes, 錯誤)；一律比對 MD5，確認與上傳時完全相同"""
    if not meta:
        return None, "沒有原始檔紀錄"
    raw = None
    lp = os.path.join(ENB_LOCAL_DIR, meta["key"])
    if os.path.exists(lp):
        with open(lp, "rb") as f:
            raw = f.read()
        if hashlib.md5(raw).hexdigest() != meta.get("md5"):
            raw = None
    if raw is None:
        sb = get_supabase_client()
        if not sb:
            return None, "本機找不到原始檔，且尚未設定 Supabase"
        try:
            raw = sb.storage.from_(ENB_BUCKET).download(meta["key"])
        except Exception as e:
            return None, f"從雲端取回原始檔失敗：{type(e).__name__}：{str(e)[:150]}"
    if hashlib.md5(raw).hexdigest() != meta.get("md5"):
        return None, "取回的檔案與上傳時的檢查碼不同，為避免提供錯誤檔案，已停止下載"
    return raw, None

ENB_RAW_SHEET_KEYS = {"unit": ["整廠用電", "整廠產量"], "plant": ["整廠用電"],
                      "mixer": ["攪拌機數據"], "grinder": ["研磨機數據"]}
_ENB_YD_KEY = {"unit": "monthly_unit", "plant": "plant"}

def _enb_page_header(item):
    """能源基線頁面上方：年份選單與狀態標示。回傳 (年份字串, 該年度資料 dict, 該頁資料) ；沒有資料回傳 (None, None, None)"""
    yrs = enb_years_for(item)
    if not yrs:
        st.info("尚未上傳這個項目的資料。管理員可在「🔒 能源基線資料管理」上傳各項能源基線追蹤表 Excel。")
        return None, None, None
    c1, c2 = st.columns([1, 3], vertical_alignment="bottom")
    y = c1.selectbox("年度", yrs, key=f"enb_year_{item}", format_func=lambda v: f"{v} 年")
    yd = st.session_state["enb"]["years"][y]
    src = (yd.get("sources") or {}).get(item)
    notes = []
    if (yd.get("computed") or {}).get(_ENB_YD_KEY.get(item, "")):
        notes.append("ℹ️ 本年度由原始數據（各年度整廠用電、各年度整廠產量）計算，尚未設定能源基線")
    ed = (yd.get("edited") or {}).get(_ENB_YD_KEY.get(item, item))
    if ed:
        notes.append(f"⚠️ 本年度有網頁修改（{ed}），與原始 Excel 不同")
    if src:
        c2.caption(f"資料來源：{src}")
    for n in notes:
        st.caption(n)
    return y, yd, _enb_item_data(yd, item)

def _enb_mark_edited(y, key):
    yd = st.session_state["enb"]["years"][y]
    yd.setdefault("edited", {})[key] = datetime.now().strftime("%Y/%m/%d %H:%M")

def _enb_get_raw(meta):
    """取回原始檔 bytes（同一份檔案在這次連線中只下載一次）"""
    cache = st.session_state.get("enb_raw")
    if cache and cache.get("key") == meta["key"]:
        return cache["bytes"], None
    raw, err = enb_fetch_file(meta)
    if raw is not None:
        st.session_state["enb_raw"] = {"key": meta["key"], "bytes": raw}
    return raw, err

def _enb_show_raw_sheets(raw, keys):
    try:
        xls = pd.ExcelFile(BytesIO(raw))
    except Exception as e:
        st.error(f"❌ 無法讀取原始檔：{e}")
        return
    names = [n for n in xls.sheet_names if any(k in n for k in keys)] if keys else xls.sheet_names
    if not names:
        st.info("原始檔裡沒有相關的工作表。")
        return
    for n in names:
        st.markdown(f"**📄 {n}**")
        df = pd.read_excel(xls, sheet_name=n, header=None).dropna(how="all").dropna(axis=1, how="all")
        st.dataframe(df.astype(str).replace({"nan": "", "None": ""}), hide_index=True, use_container_width=True)

def _enb_download_button(meta, key_sfx):
    """管理員下載原始 Excel（兩段式：先取回並比對 MD5，再顯示下載按鈕）"""
    cache = st.session_state.get("enb_raw")
    if cache and cache.get("key") == meta["key"]:
        st.download_button("⬇️ 下載原始 Excel（與上傳檔完全相同）", cache["bytes"], file_name=meta["name"],
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           use_container_width=True, key=f"enb_dl_{key_sfx}")
    elif st.button("📥 準備下載原始 Excel", use_container_width=True, key=f"enb_prep_{key_sfx}"):
        raw, err = _enb_get_raw(meta)
        if err:
            st.error(f"❌ {err}")
        else:
            st.rerun()

# ── 能源基線四頁共用：表格縮小＋右側差異分析卡片（v3.10，D2-a 版面；單位產量耗能、整廠用電量另加 U-B、E1）──
# 表格只標出「比較值」那一格：超出基線紅色、有說明但在範圍內黃色；月份旁加編號，對應右側卡片。
# 卡片只列「超出基線」「有填寫原因／處置」「有備註」的月份，依月份排列（和表格編號同順序）；其他月份不列。
def _enb_flag_items(months, values, exceed_flags, reasons, actions, notes=None):
    """整理要顯示卡片的月份。回傳清單，每項含 k（列索引）、m、reason、action、note、exceed、kind、no。
    kind：'x' 超出基線／'n' 有原因或處置／'b' 只有備註。編號依月份順序（表格由上往下讀）。"""
    _items = []
    for k, m in enumerate(months):
        _r = str(reasons[k] or "").strip() if k < len(reasons) else ""
        _a = str(actions[k] or "").strip() if k < len(actions) else ""
        _n = str(notes[k] or "").strip() if (notes and k < len(notes)) else ""
        _x = bool(exceed_flags[k])
        if _x or _r or _a or _n:
            _items.append({"k": k, "m": m, "reason": _r, "action": _a, "note": _n, "exceed": _x,
                           "kind": "x" if _x else ("n" if (_r or _a) else "b")})
    for i, it in enumerate(_items):
        it["no"] = i + 1
    return _items   # M1：依月份排列（不再把超標月份排到最前面）


def _enb_diff_from_dict(months, diff):
    """設備頁的差異分析是 {月份: {reason, action}}，轉成和單位產量耗能相同的兩個清單"""
    _d = [diff.get(str(m)) or diff.get(m) or {} for m in months]
    return [x.get("reason") or "" for x in _d], [x.get("action") or "" for x in _d]


def _enb_eq_table_html(df, value_col, items):
    """縮小版數據表（字體比「版面格式設定」的能源基線表格字體小 2px、間距較窄）。"""
    fmt = st.session_state.get("fmt", {})
    ff = fmt.get("font_family", "Noto Sans TC")
    fs = max(10, int(fmt.get("enb_table_size", 14)) - 2)
    align = fmt.get("enb_table_align", "center")
    _by_row = {it["k"]: it for it in items}
    css = (f"<style>.eqt{{width:100%;border-collapse:collapse;font-size:{fs}px;font-family:'{ff}',sans-serif;margin-bottom:8px}}"
           ".eqt th{background:#1a3a5c;color:#fff;padding:6px 6px;text-align:center;font-weight:700;border:1px solid #334155;line-height:1.3;word-break:keep-all}"
           f".eqt td{{padding:5px 6px;text-align:{align};border:1px solid #e2e8f0;color:#1e293b;white-space:nowrap}}"
           ".eqt tr:nth-child(even) td{background:#f8fafc}"
           ".eqt td.eqx{background:#fcebeb !important;color:#991b1b;font-weight:700}"
           ".eqt td.eqn{background:#fff7e6 !important;color:#7c4a03}"
           ".eqno{display:inline-block;min-width:16px;height:16px;line-height:16px;border-radius:8px;font-size:11px;"
           "text-align:center;padding:0 4px;margin-left:4px;background:#fac775;color:#633806;font-weight:700}"
           ".eqno.x{background:#e24b4a;color:#fff}.eqno.b{background:#b5d4f4;color:#0c447c}</style>")
    head = "".join(f"<th>{_html.escape(str(c))}</th>" for c in df.columns)
    body = ""
    for i, row in enumerate(df.itertuples(index=False)):
        it = _by_row.get(i)
        tds = ""
        for c, v in zip(df.columns, row):
            txt = _html.escape(str(v))
            if c == "月份" and it:
                txt += f"<span class='eqno {it['kind']}'>{it['no']}</span>"
            cls = f" class='eq{it['kind']}'" if (c == value_col and it and it["kind"] in ("x", "n")) else ""
            tds += f"<td{cls}>{txt}</td>"
        body += f"<tr>{tds}</tr>"
    # 整段 HTML 不含換行，避免 Markdown 在空白行把 HTML 截斷
    return css + f"<div style='overflow-x:auto'><table class='eqt'><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def _enb_eq_cards_html(items, months, values, uppers, lowers, stds, fv=None, fb=None, fd=None,
                       unit_sfx="", cmp_label="比標準", show_notes=False):
    """右側差異分析：摘要列＋卡片。文字來自 Excel，一律跳脫 HTML，換行改成 <br>。
    fv／fb／fd：比較值、基線上下限、超出量的數字格式；unit_sfx：比較值後面的單位（例如 " kWh"）。"""
    fv = fv or (lambda x: f"{x:,.2f}")
    fb = fb or fv
    fd = fd or fv
    def _esc(t):
        # Excel 儲存格裡的換行多半只是因為欄寬太窄（例如「夏季吹⏎冷氣」），卡片比較寬，換行反而把句子切斷：
        # 前後都是中文字或全形標點時直接接起來，其他情況（例如「4/29⏎一二廠」）換成空格
        if not t:
            return "—"
        t = re.sub(r"(?<=[\u3000-\u9fff\uff00-\uffef])\s*\n\s*(?=[\u3000-\u9fff\uff00-\uffef])", "", t)
        t = re.sub(r"\s*\n\s*", " ", t)
        return _html.escape(t)
    def _row(lb, t):
        return f"<div class='eqrw'><span class='eqlb'>{lb}</span><span>{_esc(t)}</span></div>"
    n_ex = sum(1 for it in items if it["exceed"])
    n_note = sum(1 for it in items if it["reason"] or it["action"])
    n_todo = sum(1 for it in items if it["exceed"] and not it["reason"])
    n_memo = sum(1 for it in items if it["note"])
    css = ("<style>.eqsum{font-size:13px;padding:6px 10px;background:#f1f5f9;border-radius:6px;color:#334155;margin-bottom:8px}"
           ".eqcd{border:1px solid #e2e8f0;border-left:4px solid #ef9f27;padding:8px 10px;font-size:13px;margin-bottom:8px;line-height:1.6;color:#1e293b}"
           ".eqcd.x{border-color:#e24b4a;border-left-color:#e24b4a}.eqcd.b{border-left-color:#378add}"
           ".eqst{float:right;font-size:12px;padding:0 8px;border-radius:6px}"
           ".eqst.ok{background:#eaf3de;color:#27500a}.eqst.no{background:#fcebeb;color:#991b1b}"
           ".eqrw{display:flex;gap:6px}.eqlb{color:#64748b;flex:0 0 76px}"  # 文字換行時對齊在標籤右側
           ".eqnt{font-size:12px;color:#64748b;margin-top:4px}</style>")
    _r = lambda v: "#991b1b" if v else "#1e293b"
    out = (f"<div class='eqsum'>超出基線 <b style='color:{_r(n_ex)}'>{n_ex}</b> 個月　"
           f"有說明 <b>{n_note}</b> 個月　待填寫 <b style='color:{_r(n_todo)}'>{n_todo}</b> 個月"
           + (f"　備註 <b>{n_memo}</b> 個月" if show_notes else "") + "</div>")
    for it in items:
        k = it["k"]
        v, up, low, sd = values[k], uppers[k], lowers[k], stds[k]
        if it["exceed"]:
            if v > up:
                _pos = f"{fv(v)}{unit_sfx}，高於上限 {fb(up)}（+{fd(v - up)}）"
            else:
                _pos = f"{fv(v)}{unit_sfx}，低於下限 {fb(low)}（−{fd(low - v)}）"
            if sd:
                _pos += f"｜{cmp_label} {(v - sd) / sd * 100:+.1f}%".replace("-", "−")
            _pos = f"<span style='color:#991b1b'>{_pos}</span>"
        elif v is not None and up is not None and low is not None:
            _pos = f"<span style='color:#64748b'>{fv(v)}{unit_sfx}，在範圍內（{fb(low)}～{fb(up)}）</span>"
        else:
            _pos = "<span style='color:#64748b'>本月尚無數據</span>"
        if it["kind"] == "b":
            _st = ""
        elif it["exceed"] and not it["reason"]:
            _st = "<span class='eqst no'>待填寫</span>"
        else:
            _st = "<span class='eqst ok'>已填寫</span>"
        out += f"<div class='eqcd {it['kind']}'><b>{it['m']}月</b><span class='eqno {it['kind']}'>{it['no']}</span>{_st}<br>{_pos}"
        if it["kind"] != "b":
            out += _row("原因", it["reason"]) + _row("預防／處置", it["action"])
        if it["note"]:
            out += _row("備註", it["note"])
        out += "</div>"
    # 底部說明：沒列出的月份
    _shown = {it["k"] for it in items}
    _other = sum(1 for k in range(len(months)) if k not in _shown and values[k] is not None)
    _empty = [f"{m}" for k, m in enumerate(months) if values[k] is None]
    if not items:
        _nt = "全部月份都在範圍內，沒有差異說明。"
    else:
        _nt = f"其他 {_other} 個月在範圍內、沒有說明。" if _other else ""
    if _empty:
        _nt += f"{'、'.join(_empty)} 月尚無資料。"
    if _nt:
        out += f"<div class='eqnt'>{_nt}</div>"
    return css + out


def _enb_diff_editor(prefix, ey, data, months, exceed_flags, mark_key):
    """E1：修改模式下，在卡片下方「選月份 → 編輯原因／處置 → 儲存」。
    預設停在第一個「超出基線但還沒填原因」的月份；沒有就停在第一個超標月份，再沒有就是 1 月。
    儲存方式與舊版逐月展開清單相同：寫回 data、標記網頁修改、存檔。"""
    reasons, actions = data["reason"], data["action"]
    _todo = [k for k in range(len(months)) if exceed_flags[k] and not str(reasons[k] or "").strip()]
    _exc = [k for k in range(len(months)) if exceed_flags[k]]
    _default = (_todo or _exc or [0])[0]
    def _lbl(k):
        if exceed_flags[k]:
            return f"{months[k]}月（🔴 超出基線{'，待填寫' if not str(reasons[k] or '').strip() else ''}）"
        return f"{months[k]}月" + ("（已填寫）" if (str(reasons[k] or "").strip() or str(actions[k] or "").strip()) else "")
    with st.container(border=True):
        st.markdown("**✏️ 編輯差異分析**")
        if _fl := st.session_state.pop(f"{prefix}_diff_flash", None):
            st.success(_fl)
        k = st.selectbox("月份", list(range(len(months))), index=_default, format_func=_lbl,
                         key=f"{prefix}_diff_month_{ey}")
        m = months[k]
        r = st.text_area("原因", value=reasons[k] or "", key=f"{prefix}_reason_{ey}_{m}")
        a = st.text_area("預防／處置", value=actions[k] or "", key=f"{prefix}_action_{ey}_{m}")
        if st.button(f"💾 儲存 {m} 月差異分析", key=f"{prefix}_save_diff_{ey}_{m}"):
            reasons[k], actions[k] = r, a
            _enb_mark_edited(ey, mark_key)
            save_enb(st.session_state["enb"])
            st.session_state[f"{prefix}_diff_flash"] = f"✅ 已儲存 {m} 月差異分析"
            st.rerun()


def _enb_admin_box(item):
    """各能源基線頁面最下方的管理員專區：原始 Excel 下載＋該頁相關的限制原始數據"""
    if not st.session_state.get("logged_in"):
        return
    st.divider()
    with st.expander("🔒 管理員專區：原始 Excel 與相關原始數據", expanded=False):
        files = st.session_state["enb"].get("files") or []
        if not files:
            st.info("尚未上傳原始 Excel。請到「🔒 能源基線資料管理」上傳。")
            return
        meta = files[-1]
        st.caption(f"最新原始檔：{meta['name']}（上傳於 {meta['uploaded_at']}，{meta['size'] / 1024:,.0f} KB，"
                   f"MD5 {meta['md5'][:12]}…）")
        _enb_download_button(meta, item)
        if st.toggle("顯示相關原始數據（限制資料）", key=f"enb_rawshow_{item}"):
            raw, err = _enb_get_raw(meta)
            if err:
                st.error(f"❌ {err}")
            else:
                _enb_show_raw_sheets(raw, ENB_RAW_SHEET_KEYS.get(item))

# ─────────────────────────────────────────────────────────────────────────────
# 重大能源使用設備評估表：原始檔保存、合併回 Excel（v3.8）
#   原始檔與能源基線同放在 Storage 私有空間（檔名前綴 seu_），版本紀錄存 app_meta（key＝seu_files）
#   合併回 Excel：以原始檔為底，「直接修改 xlsx 裡對應儲存格的 XML」，其他內容（19 張工作表、格式、
#   合併儲存格、圖表、外部連結、隱藏工作表）一個位元組都不動；這份檔案 openpyxl 完整模式開不了，
#   用 openpyxl 存檔也會弄丟圖表，所以不能用它寫。公式儲存格一律不覆蓋；開啟時自動重算（fullCalcOnLoad）。
# ─────────────────────────────────────────────────────────────────────────────
SEU_FILES_JSON = "seu_files.json"
SEU_WRITE_FIELDS = ("設備名稱", "設備編號", "設備型式", "設備部門", "所在棟別", "所在樓層", "消耗功率(kW)", "設備數量",
                    "負載率", "運轉時數(hr/年)", "設備年份", "自評重大性", "能效改善頻率", "改善執行難易度",
                    "設備管理者", "外包商承攬商", "相關變數")     # 使用年數在 Excel 是公式（自動計算），不寫
SEU_NUM_FIELDS = {"消耗功率(kW)", "設備數量", "負載率", "運轉時數(hr/年)", "設備年份", "自評重大性", "能效改善頻率", "改善執行難易度"}
SEU_LOG_SHEET = "網頁更新紀錄"

def seu_col_map(lit):
    """表4 各欄位的欄號（0 起算），與 read_system 讀取的位置相同；照明系統多兩欄，整組右移"""
    return {"設備名稱": 1, "設備編號": 2, "設備型式": 3, "設備部門": 6 if lit else 4, "所在棟別": 7 if lit else 5,
            "所在樓層": 8 if lit else 6, "消耗功率(kW)": 9 if lit else 7, "設備數量": 10 if lit else 8,
            "負載率": 11 if lit else 9, "運轉時數(hr/年)": 13 if lit else 11, "設備年份": 14 if lit else 12,
            "使用年數": 15 if lit else 13, "自評重大性": 20 if lit else 18, "能效改善頻率": 19 if lit else 17,
            "改善執行難易度": 21 if lit else 19, "設備管理者": 36 if lit else 34, "外包商承攬商": 37 if lit else 35,
            "相關變數": 38 if lit else 36}

def seu_files_load():
    try:
        with open(SEU_FILES_JSON, "r", encoding="utf-8") as f:
            return json.load(f) or []
    except Exception:
        pass
    sb = get_supabase_client()
    if sb:
        try:
            rows = sb.table("app_meta").select("value").eq("key", "seu_files").execute().data or []
            if rows and rows[0].get("value"):
                return json.loads(rows[0]["value"])
        except Exception:
            pass
    return []

def seu_files_save(files):
    try:
        with open(SEU_FILES_JSON, "w", encoding="utf-8") as f:
            json.dump(files, f, ensure_ascii=False)
    except Exception:
        pass
    sb = get_supabase_client()
    if sb:
        try:
            sb.table("app_meta").upsert({"key": "seu_files", "value": json.dumps(files, ensure_ascii=False),
                                         "updated_at": datetime.now().isoformat()}, on_conflict="key").execute()
        except Exception:
            pass

def _xl_col(idx0):
    s_, n = "", idx0 + 1
    while n:
        n, r = divmod(n - 1, 26)
        s_ = chr(65 + r) + s_
    return s_

def _xl_col_idx(letters):
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n - 1

def _xml_esc(t):
    return (str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))

def _xl_cell_xml(ref, value, style=None):
    sa = f' s="{style}"' if style is not None else ""
    if isinstance(value, dict):                      # v3.9：{"f": "8*23*12"} → 公式儲存格（不放快取值，開啟時重算）
        return f'<c r="{ref}"{sa}><f>{_xml_esc(value["f"])}</f></c>'
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        v = int(value) if float(value).is_integer() else value
        return f'<c r="{ref}"{sa}><v>{v}</v></c>'
    return f'<c r="{ref}"{sa} t="inlineStr"><is><t xml:space="preserve">{_xml_esc(value)}</t></is></c>'

def _xl_set_cells(xml, writes):
    """在工作表 XML 裡改寫多個儲存格。writes：[(列號, 欄號0起, 值)]。
    回傳 (新 XML, {(列, 欄): "ok"/"formula"/"norow"})。公式儲存格不改；保留原本的樣式（s 屬性）。"""
    status = {}
    by_row = {}
    for r, c, v in writes:
        by_row.setdefault(r, []).append((c, v))
    # v3.9：要改的儲存格若屬於「共用公式」（Excel 把同一欄一樣的公式存成一組，只有第一格有內容），
    # 而且是純數字算式（例如 =6*23*12），先把整組拆成各自獨立的公式，再改其中一格，其他格的公式不受影響
    _sis = set()
    for r, c, _v in writes:
        cm_ = re.search(r'<c\b[^>]*\br="%s%d"[^>]*>\s*<f\b([^>]*)' % (_xl_col(c), r), xml)
        if cm_ and 't="shared"' in cm_.group(1):
            sm_ = re.search(r'\bsi="(\d+)"', cm_.group(1))
            if sm_:
                _sis.add(sm_.group(1))
    for si in _sis:
        pat = r'<f\b(?=[^>]*\bt="shared")(?=[^>]*\bsi="%s")[^>]*?(?:/>|>[^<]*</f>)' % si
        master = next((m_ for m_ in re.finditer(pat, xml) if not m_.group(0).endswith("/>")), None)
        if not master:
            continue
        ftxt = re.sub(r"^<f\b[^>]*>|</f>$", "", master.group(0))
        if not _is_const_expr(_norm_expr(_html.unescape(ftxt))):
            continue
        xml = re.sub(pat, f"<f>{ftxt}</f>", xml)
    for r, cells in by_row.items():
        m = re.search(r'<row\b[^>]*\br="%d"[^>]*?(?:/>|>.*?</row>)' % r, xml, re.S)
        if not m:
            for c, _v in cells:
                status[(r, c)] = "norow"
            continue
        row_xml = m.group(0)
        if row_xml.endswith("/>"):
            row_xml = row_xml[:-2] + "></row>"
        for c, v in sorted(cells):
            ref = f"{_xl_col(c)}{r}"
            cm = re.search(r'<c\b[^>]*\br="%s"[^>]*?(?:/>|>.*?</c>)' % ref, row_xml, re.S)
            if cm:
                old = cm.group(0)
                fm_ = re.search(r"<f\b[^>]*?(?:/>|>(.*?)</f>)", old, re.S)
                if fm_ and not (fm_.group(1) and _is_const_expr(_norm_expr(_html.unescape(fm_.group(1))))):
                    status[(r, c)] = "formula"    # 引用其他儲存格的公式（年耗電量、使用年數、評分…）一律不動
                    continue
                sm = re.search(r'\bs="(\d+)"', old[:old.find(">") + 1])
                row_xml = row_xml[:cm.start()] + _xl_cell_xml(ref, v, sm.group(1) if sm else None) + row_xml[cm.end():]
            else:
                new_c = _xl_cell_xml(ref, v)
                pos = None
                for om in re.finditer(r'<c\b[^>]*\br="([A-Z]+)%d"' % r, row_xml):
                    if _xl_col_idx(om.group(1)) > c:
                        pos = om.start()
                        break
                if pos is None:
                    pos = row_xml.rfind("</row>")
                row_xml = row_xml[:pos] + new_c + row_xml[pos:]
            status[(r, c)] = "ok"
        xml = xml[:m.start()] + row_xml + xml[m.end():]
    return xml, status

def _xl_log_sheet_xml(rows, widths):
    """新工作表（網頁更新紀錄）XML：rows 為 [[值…]]，全部用 inline 字串／數字，不動 styles.xml"""
    cols = "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths))
    body = []
    for ri, row in enumerate(rows, start=1):
        cells = "".join(_xl_cell_xml(f"{_xl_col(ci)}{ri}",
                                     {"f": v["f"].replace("{r}", str(ri))} if isinstance(v, dict) else v)
                        for ci, v in enumerate(row) if not (v is None or (isinstance(v, str) and v == "")))
        body.append(f'<row r="{ri}">{cells}</row>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<cols>{cols}</cols><sheetData>{"".join(body)}</sheetData></worksheet>')

def _xl_sheet_paths(zf):
    wb = zf.read("xl/workbook.xml").decode("utf-8")
    rels = zf.read("xl/_rels/workbook.xml.rels").decode("utf-8")
    rid2t = {m.group(1): m.group(2) for m in re.finditer(r'<Relationship\b[^>]*\bId="([^"]+)"[^>]*\bTarget="([^"]+)"', rels)}
    rid2t.update({m.group(2): m.group(1) for m in re.finditer(r'<Relationship\b[^>]*\bTarget="([^"]+)"[^>]*\bId="([^"]+)"', rels)})
    out = {}
    for m in re.finditer(r'<sheet\b[^>]*\bname="([^"]+)"[^>]*\br:id="([^"]+)"', wb):
        t = rid2t.get(m.group(2), "")
        out[_html.unescape(m.group(1))] = t.lstrip("/") if t.startswith("/") else "xl/" + t
    return out

def seu_build_plan(raw, db):
    """比對原始評估表與網頁資料，回傳合併計畫：
    {"devices": [{"kind": "update"/"pair", "sheet", "row", "name", "code", "sys", "writes": [(欄位, 欄號, 原值, 新值)]}],
     "new": [網頁新增設備 dict], "excel_only": [(系統, 名稱, 編號)], "same": 台數}"""
    xls = pd.ExcelFile(BytesIO(raw))
    xl = []
    for sys_name, sh in SYSTEM_SHEETS.items():
        if sh in xls.sheet_names:
            for r_ in read_system(sh, sys_name, xls, with_rows=True, raw=raw):
                r_["_xl_sheet"] = sh
                xl.append(r_)
    items, n_same, web_only, _fills, _pairs, match = compare_excel_with_db(xl, db, with_match=True)
    devices, same = [], 0
    for j, x in enumerate(xl):
        if j not in match:
            continue
        i, how = match[j]
        w = db[i]
        cmap = seu_col_map("照明" in x["_xl_sheet"])
        writes = []
        _vf2ef = {v: k for k, v in EXPR_FIELDS.items()}
        for f in SEU_WRITE_FIELDS:
            if f in _vf2ef:
                # v3.9：功率／運轉時數。網頁有算式 → 寫成公式（和 Excel 原本算式相同就不動）；
                # 網頁是純數字 → 數值不同才寫數字（數值相同時保留 Excel 原本的算式）
                ef = _vf2ef[f]
                wex = _norm_expr(w.get(ef)) if w.get(ef) else ""
                xex = _norm_expr(x.get(ef)) if x.get(ef) else ""
                if wex and _is_const_expr(wex):
                    if wex != xex:
                        writes.append((f, cmap[f], ("=" + xex) if xex else _mnorm(x.get(f)), {"f": wex}))
                    continue
            wv, ev = _mnorm(w.get(f)), _mnorm(x.get(f))
            if wv == "" or wv == ev or (f in SEU_NUM_FIELDS and wv == "0" and ev != ""):
                continue                       # 網頁空白（數值欄的 0 多半是沒填）不清掉 Excel；相同不動
            if f == "設備編號" and not _has_real_code(w):
                continue                       # NOID_序號是網頁自動補的，不寫回 Excel
            nv = _sf(w.get(f)) if f in SEU_NUM_FIELDS else " ".join(str(w.get(f)).split())
            if nv is None:
                continue
            writes.append((f, cmap[f], ev, nv))
        if writes:
            devices.append({"kind": "pair" if how == "pair" else "update", "sheet": x["_xl_sheet"], "row": x["_xl_row"],
                            "sys": x["系統別"], "name": " ".join(str(w.get("設備名稱") or "").split()),
                            "code": str(w.get("設備編號") or ""), "writes": writes})
        else:
            same += 1
    excel_only = [(x["系統別"], " ".join(str(x.get("設備名稱") or "").split()), x.get("設備編號") or "（無編號）")
                  for j, x in enumerate(xl) if j not in match]
    new = [db[k] for k in web_only]
    return {"devices": devices, "new": new, "excel_only": excel_only, "same": same, "n_excel": len(xl)}

def seu_build_xlsx(raw, plan, picked_idx, base_name):
    """依合併計畫產生更新後的 xlsx（bytes）。picked_idx：要寫回的 devices 索引。
    回傳 (bytes, 實際寫入的明細 [(系統, 名稱, 編號, 欄位, 原值, 新值)], 公式略過 [(…)], 錯誤)"""
    import zipfile
    zin = zipfile.ZipFile(BytesIO(raw))
    paths = _xl_sheet_paths(zin)
    sheet_writes, meta = {}, {}
    for k in picked_idx:
        d = plan["devices"][k]
        for f, c, ov, nv in d["writes"]:
            sheet_writes.setdefault(d["sheet"], []).append((d["row"], c, nv))
            meta[(d["sheet"], d["row"], c)] = (d["sys"], d["name"], d["code"], f, ov,
                                               ("=" + nv["f"]) if isinstance(nv, dict) else nv)
    changed, done, skipped = {}, [], []
    for sh, writes in sheet_writes.items():
        p_ = paths.get(sh)
        if not p_:
            return None, [], [], f"原始檔找不到工作表「{sh}」"
        xml, stt = _xl_set_cells(zin.read(p_).decode("utf-8"), writes)
        changed[p_] = xml.encode("utf-8")
        for (r, c), st_ in stt.items():
            info = meta[(sh, r, c)]
            if st_ == "ok":
                done.append(info)
            else:
                skipped.append(info + ("公式欄，Excel 自動計算" if st_ == "formula" else "找不到該列",))
    # 網頁更新紀錄工作表
    now = datetime.now().strftime("%Y/%m/%d %H:%M")
    rows = [[f"網頁更新紀錄（{now} 由 ISO 50001 SEU 管理系統產生）"], [f"底稿：{base_name}"], [],
            ["① 網頁新增設備（原始評估表沒有，請視需要自行複製到表4）"],
            ["系統", "設備名稱", "設備編號", "設備型式", "部門", "棟別", "樓層", "消耗功率(kW)", "數量", "負載率",
             "運轉時數(hr/年)", "年耗電量(kWh)", "設備年份", "自評重大性", "能效改善頻率", "改善執行難易度", "設備管理者", "外包商承攬商", "相關變數"]]
    def _num_or_f(rec, vf, ef):             # v3.9：有算式就寫成公式
        ex = _norm_expr(rec.get(ef)) if rec.get(ef) else ""
        return {"f": ex} if _is_const_expr(ex) else _sf(rec.get(vf))
    for n_ in plan["new"]:
        rows.append([n_.get("系統別"), " ".join(str(n_.get("設備名稱") or "").split()), n_.get("設備編號"), n_.get("設備型式"),
                     n_.get("設備部門"), n_.get("所在棟別"), n_.get("所在樓層"), _num_or_f(n_, "消耗功率(kW)", "消耗功率算式"),
                     _sf(n_.get("設備數量")), _sf(n_.get("負載率")), _num_or_f(n_, "運轉時數(hr/年)", "運轉時數算式"),
                     {"f": "H{r}*I{r}*J{r}*K{r}"}, _sf(n_.get("設備年份")), _sf(n_.get("自評重大性")),
                     _sf(n_.get("能效改善頻率")), _sf(n_.get("改善執行難易度")), n_.get("設備管理者"), n_.get("外包商承攬商"), n_.get("相關變數")])
    if not plan["new"]:
        rows.append(["（無）"])
    rows += [[], ["② 修改明細（表4 中以網頁數值取代的儲存格）"], ["系統", "設備名稱", "設備編號", "欄位", "原本（Excel）", "改成（網頁）"]]
    rows += [list(x) for x in done] or [["（無）"]]
    if skipped:
        rows += [[], ["③ 未寫入（公式欄由 Excel 自動計算）"], ["系統", "設備名稱", "設備編號", "欄位", "原本（Excel）", "網頁數值", "原因"]]
        rows += [list(x) for x in skipped]
    log_xml = _xl_log_sheet_xml(rows, [10, 22, 16, 22, 14, 14, 18, 12, 8, 8, 12, 14, 10, 10, 10, 12, 12, 14, 14])
    # workbook.xml／rels／Content_Types：加入新工作表；開啟時重新計算
    wb = zin.read("xl/workbook.xml").decode("utf-8")
    rels = zin.read("xl/_rels/workbook.xml.rels").decode("utf-8")
    ct = zin.read("[Content_Types].xml").decode("utf-8")
    names = {_html.unescape(m) for m in re.findall(r'<sheet\b[^>]*\bname="([^"]+)"', wb)}
    lname = SEU_LOG_SHEET
    k_ = 2
    while lname in names:
        lname = f"{SEU_LOG_SHEET}({k_})"; k_ += 1
    sid = max(int(x) for x in re.findall(r'<sheet\b[^>]*\bsheetId="(\d+)"', wb)) + 1
    used = set(re.findall(r'\bId="(rId\d+)"', rels))
    rn = 1
    while f"rId{rn}" in used:
        rn += 1
    rid = f"rId{rn}"
    existing = set(zin.namelist())
    sn = 1
    while f"xl/worksheets/sheet{sn}.xml" in existing:
        sn += 1
    sheet_part = f"xl/worksheets/sheet{sn}.xml"
    wb = wb.replace("</sheets>", f'<sheet name="{_xml_esc(lname)}" sheetId="{sid}" r:id="{rid}"/></sheets>', 1)
    if re.search(r"<calcPr\b", wb):
        wb = re.sub(r"<calcPr\b([^>]*?)(/?)>", lambda m_: "<calcPr" + re.sub(r'\s*fullCalcOnLoad="[^"]*"', "", m_.group(1))
                    + ' fullCalcOnLoad="1"' + m_.group(2) + ">", wb, count=1)
    rels = rels.replace("</Relationships>", f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                                            f'relationships/worksheet" Target="worksheets/sheet{sn}.xml"/></Relationships>', 1)
    ct = ct.replace("</Types>", f'<Override PartName="/{sheet_part}" ContentType="application/vnd.openxmlformats-officedocument.'
                                f'spreadsheetml.worksheet+xml"/></Types>', 1)
    # v3.9：有公式儲存格被改成數值或新公式時，calcChain.xml（Excel 的計算順序快取）會過期，開檔時可能跳出修復提示；
    # 直接移除，Excel 開啟時會自動重建（不影響任何資料與公式）
    drop = set()
    if "xl/calcChain.xml" in zin.namelist():
        drop.add("xl/calcChain.xml")
        rels = re.sub(r'<Relationship\b[^>]*\bTarget="calcChain\.xml"[^>]*/>', "", rels)
        ct = re.sub(r'<Override\b[^>]*\bPartName="/xl/calcChain\.xml"[^>]*/>', "", ct)
    changed.update({"xl/workbook.xml": wb.encode("utf-8"), "xl/_rels/workbook.xml.rels": rels.encode("utf-8"),
                    "[Content_Types].xml": ct.encode("utf-8")})
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as zout:
        for info in zin.infolist():
            if info.filename in drop:
                continue
            data = changed.get(info.filename)
            zout.writestr(info, data if data is not None else zin.read(info.filename))
        zout.writestr(zipfile.ZipInfo(sheet_part, date_time=datetime.now().timetuple()[:6]), log_xml.encode("utf-8"),
                      compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue(), done, skipped, None

def seu_verify_xlsx(raw, new_bytes, done_cells):
    """產生後自動檢查：①沒改的檔案內容逐位元組相同 ②改過的 XML 格式正確 ③改過的儲存格值正確、表4 其他儲存格不變
    ④新工作表存在。done_cells：{(工作表, 列號, 欄號0起): 新值}。回傳錯誤清單（空＝通過）"""
    import zipfile
    import xml.etree.ElementTree as _ET
    errs = []
    zo, zn = zipfile.ZipFile(BytesIO(raw)), zipfile.ZipFile(BytesIO(new_bytes))
    mod = {p for p in zn.namelist() if p not in zo.namelist() or zn.read(p) != zo.read(p)}
    allowed_xml = {"xl/workbook.xml", "xl/_rels/workbook.xml.rels", "[Content_Types].xml"}
    paths = _xl_sheet_paths(zo)
    allowed_xml |= {paths[sh] for sh in {k[0] for k in done_cells}}
    for p in mod:
        if p in zo.namelist() and p not in allowed_xml:
            errs.append(f"不應變動的檔案內容被改到：{p}")
        try:
            _ET.fromstring(zn.read(p))
        except Exception as e:
            errs.append(f"{p} XML 格式錯誤：{e}")
    if len([p for p in mod if p not in zo.namelist()]) != 1:
        errs.append("新增工作表數量不正確")
    removed = [p for p in zo.namelist() if p not in zn.namelist()]
    if any(p != "xl/calcChain.xml" for p in removed):
        errs.append("有不應刪除的檔案內容：" + "、".join(p for p in removed if p != "xl/calcChain.xml"))
    # v3.9：寫成公式的儲存格（沒有快取值，pandas 讀不到數字）改檢查 XML 裡的公式內容
    _fcells = {k: v for k, v in done_cells.items() if isinstance(v, dict)}
    _xml_new = {}
    for (sh, r_, c_), v in _fcells.items():
        if sh not in _xml_new:
            _xml_new[sh] = zn.read(paths[sh]).decode("utf-8")
        cm_ = re.search(r'<c\b[^>]*\br="%s%d"[^>]*>(.*?)</c>' % (_xl_col(c_), r_), _xml_new[sh], re.S)
        got = re.search(r"<f>(.*?)</f>", cm_.group(1)) if cm_ else None
        if not got or _norm_expr(_html.unescape(got.group(1))) != _norm_expr(v["f"]):
            errs.append(f"{sh} {_xl_col(c_)}{r_} 應為公式 ={v['f']}，實際 {got.group(1) if got else '（不是公式）'}")
    xo, xn = pd.ExcelFile(BytesIO(raw)), pd.ExcelFile(BytesIO(new_bytes))
    if xn.sheet_names[:len(xo.sheet_names)] != xo.sheet_names or len(xn.sheet_names) != len(xo.sheet_names) + 1:
        errs.append("工作表清單與原檔不符")
    for sh in {k[0] for k in done_cells}:
        do, dn = pd.read_excel(xo, sheet_name=sh, header=None), pd.read_excel(xn, sheet_name=sh, header=None)
        for r_ in range(max(len(do), len(dn))):
            for c_ in range(max(do.shape[1], dn.shape[1])):
                vo = do.iat[r_, c_] if r_ < len(do) and c_ < do.shape[1] else None
                vn = dn.iat[r_, c_] if r_ < len(dn) and c_ < dn.shape[1] else None
                key = (sh, r_ + 1, c_)
                if key in _fcells:
                    continue
                if key in done_cells:
                    if _mnorm(vn) != _mnorm(done_cells[key]):
                        errs.append(f"{sh} {_xl_col(c_)}{r_ + 1} 應為 {done_cells[key]}，實際 {vn}")
                elif _mnorm(vo) != _mnorm(vn):
                    errs.append(f"{sh} {_xl_col(c_)}{r_ + 1} 不應變動（{vo} → {vn}）")
                if len(errs) > 20:
                    return errs
    return errs

def get_default_enb():
    """兩張能源基線追蹤表的預設示範資料（可於修改模式覆蓋）"""
    return {
        # ── 每月單位產量耗能 ──────────────────────────────────
        "monthly_unit": {
            "kwh":        [97700, 95000, 110900, 119835, 142949, 143479,
                            153573, 148013, 146538, 137559, 87300, None],
            "production": [65.76, 107.78, 100.16, 104.39, 104.24, 103.73,
                            106.26, 80.68, 91.30, 116.40, 115.27, None],
            "std":        [1100, 1100, 1300, 1300, 1300, 1300,
                           1300, 1300, 1300, 1300, 1300, 1300],
            "adj_upper":  [1250, 1250, 1450, 1450, 1450, 1450,
                           1450, 1450, 1450, 1450, 1450, 1450],
            "adj_lower":  [950, 950, 1150, 1150, 1150, 1150,
                           1150, 1150, 1150, 1150, 1150, 1150],
            "note": ["", "", "調整能源基線，調整為1300", "4/29 一二廠太陽能開始自發自用",
                     "", "", "", "", "", "", "", ""],
            "reason": [
                "超出能源基線調整時機原因，1月有春節假期，工作天數減少，導致kWh/噸的數據上升。",
                "本月產能提升，冬季不會使用冷氣，整廠耗電量下降。",
                "本月整廠用電提升，冷氣開始在運轉",
                "本月整廠用電提升，冷氣開始在運轉",
                "", "", "",
                "訂單量減少，導致產量下降，加上夏季吹冷氣提高整廠用電",
                "訂單量減少，導致產量下降，加上夏季吹冷氣提高整廠用電",
                "",
                "冬季冷氣使用頻率下降，整廠耗電量下降",
                "",
            ],
            "action": [
                "kWh/噸超出能源基線是春節假期造成，無預防及處置。",
                "持續追蹤製程用電與產能比例變化",
                "調整能源基線，調整為1300",
                "持續追蹤製程用電與產能比例變化",
                "", "", "",
                "逐步汰換二廠定頻中央空調設備，改變頻一級能效分離式冷氣",
                "逐步汰換二廠定頻中央空調設備，改變頻一級能效分離式冷氣",
                "",
                "持續追蹤製程用電與產能比例變化",
                "",
            ],
        },
        # ── 整廠用電量 ────────────────────────────────────────
        "plant": {
            "actual":       [120789, 114250, 133786, 146089, 173437, 178333,
                              190733, 187579, 184269, 180551, None, None],
            "baseline_prev":[131702, 119864, 152710, 154370, 163450, 175676,
                              193083, 195537, 181038, 174478, 142999, 126734],
            "adj_upper":    [158042.4, 143836.8, 183252, 185244, 196140, 210811.2,
                              231699.6, 234644.4, 217245.6, 209373.6, 171598.8, 152080.8],
            "adj_lower":    [105361.6, 95891.2, 122168, 123496, 130760, 140540.8,
                              154466.4, 156429.6, 144830.4, 139582.4, 114399.2, 101387.2],
            "reason": [""] * 12,
            "action": [""] * 12,
        },
        # ── 重大能源使用設備（個別設備，動態偵測，預設空清單，請用 Excel 同步）──
        "equipment": [],
    }

def get_builtin_data():
    """全廠設備資料（含照片，打包時間：2026/08/17 11:55）
    共 335 台設備
    """
def get_builtin_data():
    """全廠設備資料（含照片）。實際資料存放在同目錄的 BUILTIN_DATA_JSON 檔，
    這裡只負責載入，避免把 335 筆設備、含照片的資料內嵌在原始碼裡造成檔案過於龐大、難以維護。
    找不到該檔案時回傳空清單，讓上層邏輯改用 Excel 或提示使用者上傳。"""
    if not os.path.exists(BUILTIN_DATA_JSON):
        return []
    try:
        with open(BUILTIN_DATA_JSON, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []

def init_from_excel():
    if os.path.exists(EXCEL_FILE):
        # 本機環境：讀取真實 Excel
        recs = []
        for s, sh in SYSTEM_SHEETS.items():
            recs.extend(read_system(sh, s, raw=EXCEL_FILE))
        return recs if recs else get_builtin_data()
    else:
        # 雲端環境：使用內建示範資料
        return get_builtin_data()

# ─────────────────────────────────────────────────────────────────────────────
# 4-1. Excel 合併匯入：比對上傳的 Excel 與網頁目前的設備清單
#      只新增 Excel 有、網頁沒有的設備；數值有變動的由管理員逐台勾選才套用；
#      照片一律不動，網頁有、Excel 沒有的設備也不刪除。
# ─────────────────────────────────────────────────────────────────────────────
# 比對欄位＝會上傳到雲端的欄位（與 _sync_sigs 相同，不含系統別）。
# 「能效改善頻率」「改善執行難易度」（_MERGE_EXTRA）是後來才存進雲端的欄位，舊資料多半是空白：
#   網頁空白、Excel 有值 → 列為「補填」，由一個勾選框整批處理；
#   兩邊都有值但不同   → 才列為「變動」，逐台勾選；Excel 空白則不動網頁的值。
_MERGE_FIELDS = ("設備名稱", "設備編號", "設備型式", "設備部門", "所在棟別", "所在樓層", "消耗功率(kW)", "設備數量",
                 "負載率", "運轉時數(hr/年)", "設備年份", "使用年數", "自評重大性", "設備管理者", "外包商承攬商", "相關變數")
_MERGE_EXTRA  = ("能效改善頻率", "改善執行難易度")
_XL_SCORE_KEYS = ("_xl_seu_kwh_score", "_xl_seu_kw_score", "_xl_sc", "_xl_seu", "_xl_pri_share", "_xl_pri_age",
                  "_xl_pri_op", "_xl_pri_freq", "_xl_pri_diff", "_xl_pri_score", "_xl_pri_tag")
_MERGE_LABEL = {"消耗功率(kW)": "功率", "運轉時數(hr/年)": "運轉時數", "外包商承攬商": "外包商",
                "能效改善頻率": "頻率", "改善執行難易度": "難易度", "消耗功率算式": "功率算式", "運轉時數算式": "時數算式"}

def _mnorm(v):
    """比對用的正規化：空值一律當空字串、2 與 2.0 視為相同、多餘空白與換行忽略。"""
    if v is None or v == "":
        return ""
    try:
        if isinstance(v, float) and math.isnan(v):
            return ""
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return " ".join(str(v).split())

def _has_real_code(rec):
    """有真正的設備編號（不是空白，也不是上傳雲端時自動補的 NOID_序號）"""
    c = str(rec.get("設備編號") or "").strip()
    return bool(c) and not c.startswith("NOID_")

def _merge_key(rec):
    """判斷「同一台」的依據：有編號用 系統別＋編號；沒編號用 系統別＋名稱＋部門＋棟別＋樓層"""
    sysn = _mnorm(rec.get("系統別"))
    if _has_real_code(rec):
        return ("ID", sysn, _mnorm(rec.get("設備編號")))
    return ("NO", sysn) + tuple(_mnorm(rec.get(k)) for k in ("設備名稱", "設備部門", "所在棟別", "所在樓層"))

def read_excel_for_merge(file_bytes):
    """讀取上傳的評估表 Excel（表4-1～4-5），回傳 (設備清單, 缺少的分頁名稱清單)"""
    xls = pd.ExcelFile(BytesIO(file_bytes))
    missing = [sh for sh in SYSTEM_SHEETS.values() if sh not in xls.sheet_names]
    recs = []
    for s_, sh in SYSTEM_SHEETS.items():
        if sh in xls.sheet_names:
            recs.extend(read_system(sh, s_, xls, raw=file_bytes))
    return recs, missing

def compare_excel_with_db(xl_recs, db, with_match=False):
    """逐台比對。回傳 (items, 相同台數, 網頁有_Excel無的索引清單, 補填清單, 對應清單)
    對應清單每筆：{"kind": "pair", "xl", "db", "diffs", "default": 預設是否勾選, "warn": 提醒文字}
      ＝比對不到、但「同系統、同名稱、同部門、同棟別、同功率」的網頁設備（編號或位置不同），可能是同一台。
    補填清單每筆：(網頁索引, Excel 索引, [要補填的欄位])；只有補填、沒有其他差異的設備算在「相同」裡。
    items 每筆：{"kind": "new"/"change", "xl": Excel 索引, "db": 網頁索引, "diffs": [(欄位, 網頁值, Excel值)], "dup": bool}
    同一個比對依據有好幾台（例如編號重複、或多台同名同位置的無編號設備）時，先配內容完全相同的，再配差異最少的。"""
    def _diffs(i, x):
        d = [(f, _mnorm(db[i].get(f)), _mnorm(x.get(f))) for f in _MERGE_FIELDS
             if f != "設備編號" and _mnorm(db[i].get(f)) != _mnorm(x.get(f))]
        for f in list(_MERGE_EXTRA) + list(EXPR_FIELDS):      # v3.9：功率／運轉時數算式也比對（兩邊都有才算變動）
            a, b = _mnorm(db[i].get(f)), _mnorm(x.get(f))
            if a and b and a != b:
                d.append((f, a, b))
        return d
    groups = {}
    for i, r in enumerate(db):
        groups.setdefault(_merge_key(r), []).append(i)
    # 同一個比對依據有好幾台時（例如好幾台同部門、同位置的「冷氣機」）：
    # 第一輪先配「內容完全相同」的，第二輪剩下的再配「差異最少」的，避免依順序配對造成錯位。
    match = {}
    for exact in (True, False):
        for j, x in enumerate(xl_recs):
            if j in match:
                continue
            cands = groups.get(_merge_key(x)) or []
            best = None
            for i in cands:
                d = _diffs(i, x)
                if exact and d:
                    continue
                if best is None or len(d) < len(best[1]):
                    best = (i, d)
                    if not d:
                        break
            if best is not None:
                cands.remove(best[0]); match[j] = best
    used, items, n_same, fills = set(), [], 0, []
    for j, x in enumerate(xl_recs):
        if j not in match:
            items.append({"kind": "new", "xl": j, "db": None, "diffs": [], "dup": False})
            continue
        i, diffs = match[j]; used.add(i)
        _fill = [f for f in _MERGE_EXTRA if not _mnorm(db[i].get(f)) and _mnorm(x.get(f))]
        # v3.9：網頁沒有算式、Excel 有算式且算出來的數值相同 → 補填算式（例如 Excel 的 =6*23*12）
        _fill += [ef for ef, vf in EXPR_FIELDS.items()
                  if not _mnorm(db[i].get(ef)) and _mnorm(x.get(ef)) and _mnorm(db[i].get(vf)) == _mnorm(x.get(vf))]
        if _fill:
            fills.append((i, j, _fill))
        if diffs:
            items.append({"kind": "change", "xl": j, "db": i, "diffs": diffs, "dup": False})
        else:
            n_same += 1
    web_only = [i for i in range(len(db)) if i not in used]

    # 對應：新增的設備 ↔ 網頁有、Excel 無的設備，「同系統、同名稱、同部門、同棟別、同功率」就列為可能是同一台
    #（常見原因：Excel 改了編號，或改了樓層／位置的寫法）。第一輪先配型式也相同的，第二輪再配型式不同的；
    # 同一台網頁設備只會配一次，候選有好幾台時配差異最少的。
    def _pkey(r):
        return tuple(_mnorm(r.get(k)) for k in ("系統別", "設備名稱", "設備部門", "所在棟別", "消耗功率(kW)"))
    def _pdiffs(i, x):
        d = [(f, _mnorm(db[i].get(f)), _mnorm(x.get(f))) for f in _MERGE_FIELDS
             if _mnorm(db[i].get(f)) != _mnorm(x.get(f)) and (f != "設備編號" or _has_real_code(x))]
        for f in list(_MERGE_EXTRA) + list(EXPR_FIELDS):      # v3.9：功率／運轉時數算式也比對（兩邊都有才算變動）
            a, b = _mnorm(db[i].get(f)), _mnorm(x.get(f))
            if a and b and a != b:
                d.append((f, a, b))
        return d
    free = set(web_only)
    pairs, pmatch = [], {}
    new_js = [it["xl"] for it in items if it["kind"] == "new"]
    for same_type in (True, False):
        for j in new_js:
            if j in pmatch:
                continue
            x = xl_recs[j]
            best = None
            for i in sorted(free):
                if _pkey(db[i]) != _pkey(x):
                    continue
                if same_type and _mnorm(db[i].get("設備型式")) != _mnorm(x.get("設備型式")):
                    continue
                d = _pdiffs(i, x)
                if best is None or len(d) < len(best[1]):
                    best = (i, d)
            if best is not None:
                free.discard(best[0]); pmatch[j] = best
    codes_all = {}
    for k, r in enumerate(db):
        codes_all.setdefault(_mnorm(r.get("設備編號")), []).append(k)
    for j in new_js:
        if j not in pmatch:
            continue
        i, d = pmatch[j]; x = xl_recs[j]
        if not d:
            # 內容完全相同、只是網頁有編號而 Excel 沒填（例如飲水供應機）：視為同一台，算在「相同」，不必再勾選
            n_same += 1
            _fill = [f for f in _MERGE_EXTRA if not _mnorm(db[i].get(f)) and _mnorm(x.get(f))]
            _fill += [ef for ef, vf in EXPR_FIELDS.items()
                      if not _mnorm(db[i].get(ef)) and _mnorm(x.get(ef)) and _mnorm(db[i].get(vf)) == _mnorm(x.get(vf))]
            if _fill:
                fills.append((i, j, _fill))
            continue
        warn = []
        if _mnorm(db[i].get("設備型式")) != _mnorm(x.get("設備型式")):
            warn.append("型式不同")
        if _has_real_code(x) and any(k != i for k in codes_all.get(_mnorm(x.get("設備編號")), [])):
            warn.append("新編號與網頁另一台相同（照片檔會共用）")
        pairs.append({"kind": "pair", "xl": j, "db": i, "diffs": d, "default": not warn, "warn": "、".join(warn)})
    items = [it for it in items if not (it["kind"] == "new" and it["xl"] in pmatch)]
    web_only = [i for i in web_only if i in free]

    # 「可能重複」：剩下的新增設備，在剩下的「網頁有、Excel 無」裡仍找得到同系統、同名稱、同部門、同棟別、同功率的設備
    left = {_pkey(db[i]) for i in web_only}
    for it in items:
        if it["kind"] == "new":
            it["dup"] = _pkey(xl_recs[it["xl"]]) in left
    if with_match:                     # 「合併回 Excel」需要每筆 Excel 列對應到哪一台網頁設備：{Excel 索引: (網頁索引, "key"/"pair")}
        _m = {j: (v[0], "key") for j, v in match.items()}
        _m.update({j: (v[0], "pair") for j, v in pmatch.items()})
        return items, n_same, web_only, fills, pairs, _m
    return items, n_same, web_only, fills, pairs

def apply_excel_merge(db, xl_recs, items, fills=()):
    """把勾選的 items（new／change／pair／pair_web）與補填清單套用到 db（就地修改），回傳 (新增台數, 更新台數, 補填台數, 對應台數)。
    對應（以 Excel 為準，pair）：網頁那台改成 Excel 的資料（Excel 有編號才改編號），照片保留。
    對應（以網頁為準，pair_web）：網頁那台不動，只補填空白的「能效改善頻率」「改善執行難易度」。
    補填：只填入網頁仍是空白的「能效改善頻率」「改善執行難易度」，不改其他欄位與分數。
    新增：加在清單最後面（原有設備順序不變），沒有編號的直接給一個不重複的 NOID_序號；
    更新：只改數值欄位與 Excel 算好的分數，照片與設備編號不動。"""
    codes = {str(r.get("設備編號") or "").strip() for r in db}
    nums = [int(m.group(1)) for c in codes for m in [re.match(r"NOID_(\d+)$", c)] if m]
    nxt = max(nums + [len(db) - 1]) + 1
    n_new = n_chg = n_pair = 0
    for it in items:
        x = xl_recs[it["xl"]]
        if it["kind"] == "pair_web":       # 以網頁為準：網頁那台不動，只補填空白的頻率／難易度
            rec = db[it["db"]]
            for f in _MERGE_EXTRA:
                if not _mnorm(rec.get(f)) and _mnorm(x.get(f)):
                    rec[f] = x.get(f)
            n_pair += 1
            continue
        if it["kind"] in ("change", "pair"):
            rec = db[it["db"]]
            for f in _MERGE_FIELDS:
                if f != "設備編號" or (it["kind"] == "pair" and _has_real_code(x)):
                    rec[f] = x.get(f)
            for f in _MERGE_EXTRA:          # Excel 空白時不動網頁的值
                if _mnorm(x.get(f)):
                    rec[f] = x.get(f)
            for ef in EXPR_FIELDS:          # v3.9：數值改成 Excel 的，算式也跟著 Excel（Excel 沒有算式就清掉），兩者才一致
                rec[ef] = x.get(ef) or None
            for k in _XL_SCORE_KEYS:
                rec[k] = x.get(k)
            if it["kind"] == "pair":
                n_pair += 1
            else:
                n_chg += 1
        else:
            rec = dict(x)
            rec["外觀照片"] = rec["銘牌照片"] = rec["銘牌照片2"] = None
            if not _has_real_code(rec):
                while f"NOID_{nxt}" in codes:
                    nxt += 1
                rec["設備編號"] = f"NOID_{nxt}"; codes.add(rec["設備編號"]); nxt += 1
            db.append(rec)
            n_new += 1
    n_fill = 0
    for i, j, flds in fills:
        done = False
        for f in flds:
            if not _mnorm(db[i].get(f)) and _mnorm(xl_recs[j].get(f)):
                db[i][f] = xl_recs[j].get(f); done = True
        n_fill += done
    return n_new, n_chg, n_fill, n_pair

# ─────────────────────────────────────────────────────────────────────────────
# 5. Session 初始化
# ─────────────────────────────────────────────────────────────────────────────
if "logged_in" not in st.session_state:
    st.session_state["logged_in"] = False
if "edit_mode" not in st.session_state:
    st.session_state["edit_mode"] = False
if "font_size" not in st.session_state:
    st.session_state["font_size"] = 14
if "table_align" not in st.session_state:
    st.session_state["table_align"] = "center"
# 各頁面格式設定
_SB_FAST_MODE = True   # 以下到「能源基線載入完成」之間的 Supabase 請求都使用短逾時連線
if ("fmt" not in st.session_state or "db" not in st.session_state or "enb" not in st.session_state) and not (
        os.path.exists(DB_JSON) and os.path.exists(ENB_JSON) and os.path.exists(LAYOUT_JSON)):
    _pf_err = _sb_preflight()
    if _pf_err:
        _SB_FAST_DEAD = True
        if not os.path.exists(DB_JSON):     # 本地沒有設備存檔，只能靠內建資料 → 要提醒管理員
            st.session_state["cloud_offline"] = f"下載失敗：{_pf_err}"
if "fmt" not in st.session_state:
    _saved_layout = load_layout() or pull_layout_from_supabase()
    st.session_state["fmt"] = _saved_layout if _saved_layout else {
        # 儀表板：標題(KPI數字/提示框數字/圖表標題) / 圖片字體(圖例/座標軸/數據標籤) / 表格
        "dash_title_size":  28,
        "dash_chart_font_size": 13,
        "dash_table_size":  14,
        "dash_table_align": "center",
        # 設備盤查：標題(展開卡標題/摘要卡片數字/設備明細數字) / 表格（無圖表）
        "equip_title_size": 14,
        "equip_table_size":  16,
        "equip_table_align":      "center",
        # 評分標準：標題(章節標題) / 表格（無圖表）
        "score_title_size": 18,
        "score_table_size": 14,
        "score_table_align":"center",
        # 能源換算：標題(KPI數字/圖表標題) / 圖片字體 / 表格
        "energy_title_size": 16,
        "energy_chart_font_size": 13,
        "energy_table_size": 14,
        "energy_table_align":"center",
        # 負載分析：標題(KPI數字/圖表標題) / 圖片字體 / 表格
        "load_title_size": 16,
        "load_chart_font_size": 13,
        "load_table_size":  14,
        "load_table_align": "center",
        # 能源基線追蹤（單位產量耗能／整廠用電量／重大設備）：標題(KPI數字/圖表標題) / 圖片字體 / 表格
        "enb_title_size": 16,
        "enb_chart_font_size": 13,
        "enb_table_size": 14,
        "enb_table_align": "center",
        # 全域字型
        "font_family": "Noto Sans TC",
    }
if "db" not in st.session_state:
    # v3.7：每次開網頁先核對雲端版本號（很小的請求）——
    #   本地存檔＝雲端同一版、且沒有未上傳的修改 → 直接用本地存檔（快、不耗流量），標示「雲端（已核對）」
    #   本地沒有存檔、版本不同、或本地有未上傳的修改 → 從雲端下載；本地有未上傳修改時不覆蓋共用存檔，
    #     只提醒管理員（管理員可選擇載入本地存檔繼續編輯）
    #   雲端查不到版本（連線失敗）→ 照舊：有本地存檔用本地，沒有就用內建資料並顯示重新連線紅框
    saved = load_json()
    _meta = load_equip_meta()
    _cv, _cv_err = (None, "啟動前檢查連不上雲端") if _SB_FAST_DEAD else get_cloud_equip_version()
    _dirty = bool(saved is not None and _meta.get("dirty"))
    if saved is not None and _cv is not None and _meta.get("version") is not None \
            and _meta.get("version") == _cv and not _dirty:
        st.session_state["db"] = saved
        st.session_state["data_source"] = "cloud"
        st.session_state["cloud_version"] = _cv
        st.session_state["synced_sigs"] = _sync_sigs(saved)
    elif _cv is not None:
        from_supabase, _err = pull_equipment_from_supabase()
        if from_supabase:
            st.session_state["db"] = from_supabase
            st.session_state["data_source"] = "cloud"
            st.session_state["cloud_version"] = _cv
            st.session_state["synced_sigs"] = _sync_sigs(from_supabase)
            if _dirty:
                st.session_state["local_dirty_pending"] = _meta.get("dirty_at") or "?"
            else:
                save_json(from_supabase, mark_dirty=False)   # 順便寫回本地，當作之後開網頁的快取
                save_equip_meta(_cv if _photos_complete() else None)
        elif saved is not None:
            st.session_state["db"] = saved
            st.session_state["data_source"] = "local"
            st.session_state["synced_sigs"] = None
        else:
            if _err and str(_err).startswith("下載失敗"):
                st.session_state["cloud_offline"] = _err
            builtin = get_builtin_data()
            st.session_state["db"] = builtin if builtin else init_from_excel()
            st.session_state["data_source"] = "builtin" if builtin else "excel"
            st.session_state["synced_sigs"] = None
    elif saved is not None:
        st.session_state["db"] = saved
        st.session_state["data_source"] = "local"        # 雲端查不到版本（或沒設定 Supabase）：沒有同步基準
        st.session_state["synced_sigs"] = None
    else:
        # 本地檔案不存在（例如剛重新部署過）：先試著從 Supabase 抓回上次的資料，
        # 這是解決「重新部署後照片消失」問題的關鍵一步。
        from_supabase, _err = pull_equipment_from_supabase()
        if from_supabase:
            st.session_state["db"] = from_supabase
            st.session_state["data_source"] = "cloud"
            st.session_state["synced_sigs"] = _sync_sigs(from_supabase)
            save_json(from_supabase, mark_dirty=False)   # 順便寫回本地，當作這次 session 的快取
        else:
            # 雲端「連不上」（逾時、Supabase 暫停、網路不通）與「資料表是空的／沒設定」不同：
            # 前者要提醒管理員目前顯示的是沒有雲端照片的內建資料，不要在這個狀態下編輯或上傳。
            if _err and str(_err).startswith("下載失敗"):
                st.session_state["cloud_offline"] = _err
            # 再退回 Excel 或內建示範資料
            builtin = get_builtin_data()
            st.session_state["db"] = builtin if builtin else init_from_excel()
            st.session_state["data_source"] = "builtin" if builtin else "excel"
            st.session_state["synced_sigs"] = None

if "enb" not in st.session_state:
    # v3.8：多年度格式。順序：本地存檔 → 雲端 app_meta（enb_data）→ 舊版單一年度資料表 → 預設示範資料；
    # 舊版單一年度資料一律轉成多年度格式（放在 2025 年，上傳新的 Excel 後會被正式資料取代）
    _enb0 = _enb_migrate(load_enb())
    if _enb0 is None:
        _enb0 = _enb_migrate(_enb_pull_cloud())
        if _enb0 is None:
            default_enb = get_default_enb()
            mu, _ = pull_enb_monthly_unit_from_supabase()
            pl, _ = pull_enb_plant_from_supabase()
            eq, _ = pull_enb_equipment_from_supabase()
            default_enb["monthly_unit"] = mu if mu else default_enb["monthly_unit"]
            default_enb["plant"] = pl if pl else default_enb["plant"]
            default_enb["equipment"] = eq if eq else default_enb["equipment"]
            _enb0 = _enb_migrate(default_enb)
        try:
            with open(ENB_JSON, "w", encoding="utf-8") as f:
                json.dump(_enb0, f, ensure_ascii=False, default=str)
        except Exception:
            pass
    st.session_state["enb"] = _enb0
if "plant_power" not in st.session_state:
    st.session_state["plant_power"] = load_plant_power()   # v3.10：儀表板年度用電（沒匯入過為 None）
_SB_FAST_MODE = False  # 啟動載入結束，之後的 Supabase 操作回到一般連線

# ─────────────────────────────────────────────────────────────────────────────
# Excel 匯出：輸出成「重大能源使用設備評估表」的 表4-1～表4-5 版面
# ─────────────────────────────────────────────────────────────────────────────
_XL_WIDTH_STD = [5.1, 16.1, 16.7, 17.5, 13.1, 13.0, 11.0, 8.7, 8.1, 7.1, 9.7, 8.1, 7.1, 13.0, 12.0, 8.1, 13.8, 8.5, 9.3, 9.5, 7.8, 6.8, 8.5, 7.3, 8.5, 8.8, 7.1, 7.7, 7.8, 8.5, 13.0, 9.7, 15.5, 26.5, 12.8, 11.3, 22.1]
_XL_WIDTH_LIT = [6.0, 15.7, 12.5, 10.5, 20.5, 19.1, 11.0, 13.0, 11.0, 8.1, 7.1, 13.0, 10.3, 7.1, 13.0, 13.0, 12.0, 9.1, 11.1, 8.8, 8.1, 13.0, 8.8, 6.1, 8.1, 7.0, 11.1, 11.5, 11.5, 9.1, 8.5, 8.8, 8.5, 9.1, 11.0, 11.1, 9.7, 7.0, 13.0]
_XL_SHEET_31A = "表3-1a、重大能源使用鑑別因子(電力)"
_XL_SHEET_32 = "表3-2、優先改善項目鑑別因子"
_XL_SHEET_5 = "表5、各系統耗能佔比分析(電力)"

def build_assessment_xlsx(records):
    """把設備資料輸出成與原始評估表一致的 Excel（表4-1～4-5），回傳 .xlsx 的位元組。
    - 輸入欄位（名稱、功率、負載率、時數…）寫入數值；計算欄位（耗電量、佔比、各項分數、鑑別）
      寫入與原始評估表相同的公式，並附上 表3-1a、表3-2（查表）與 表5（全廠推算總用電量），
      所以在 Excel 裡改輸入值，分數會自動重算。
    - 原始檔的「耗能佔比」公式引用外部活頁簿（過期的分母），這裡改為引用本檔的 表5，
      「優先改善項目鑑別」也改為引用本檔的 表3-2。
    - 不含照片。"""
    import io
    from datetime import datetime as _dt
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter as L

    thin = Side(style="thin")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center")
    center_wrap = Alignment(horizontal="center", vertical="center", wrap_text=True)
    f12 = Font(name="Times New Roman", size=12)
    f12b = Font(name="Times New Roman", size=12, bold=True)
    fill = lambda rgb: PatternFill("solid", fgColor=rgb)

    wb = Workbook()
    ws0 = wb.active
    ws0.title = "匯出說明"

    # ── 表3-1a、表3-2：查表（VLOOKUP 近似比對，以各級「下限」判定，與原始評估表相同）
    def put(ws, ref, v, font=f12, fmt=None, bold=False, fl=None):
        c = ws[ref]; c.value = v; c.font = f12b if bold else font
        c.alignment = center
        if fmt: c.number_format = fmt
        if fl: c.fill = fill(fl)
        return c

    def band_table(ws, r0, title, unit, bands, labels=None, lo_fmt=None, hi_fmt=None):
        put(ws, f"B{r0-1}", title, bold=True, fl="99CCFF"); put(ws, f"F{r0-1}", "分數", bold=True, fl="99CCFF")
        for i, (lo, hi, sc) in enumerate(bands):
            r = r0 + i
            put(ws, f"B{r}", lo, fmt=lo_fmt); put(ws, f"C{r}", "~")
            if hi is not None: put(ws, f"D{r}", hi, fmt=hi_fmt)
            put(ws, f"E{r}", (labels[i] if labels and labels[i] else unit))
            put(ws, f"F{r}", sc)

    w31 = wb.create_sheet(_XL_SHEET_31A)
    band_table(w31, 3, "單一設備耗電量", "kWh", [(0, 2499, 1), (2500, 5499, 2), (5500, 7499, 3), (7500, 9999, 4), (10000, None, 5)])
    band_table(w31, 10, "單一設備消耗功率", "kW", [(0, 2.4, 1), (2.5, 4.9, 2), (5, 7.4, 3), (7.5, 9, 4), (10, None, 5)])
    band_table(w31, 17, "設備管控評估", "", [(0, 1, 1), (2, 2, 2), (3, 3, 3), (4, 4, 4), (5, 5, 5)],
               labels=["非重要管控項目", "", "需再評估", "", "既有或應該列入管控"])
    put(w31, "B23", "重大能源使用鑑別", bold=True, fl="99CCFF"); put(w31, "F23", "級別", bold=True, fl="99CCFF")
    for i, (lo, hi, tag) in enumerate([(0, 1.9, "-"), (2, 2.9, "-"), (3, 3.9, "-"), (4, 5, "A")]):
        r = 24 + i
        put(w31, f"B{r}", lo); put(w31, f"C{r}", "~"); put(w31, f"D{r}", hi); put(w31, f"E{r}", "分"); put(w31, f"F{r}", tag)
    put(w31, "H2", "鑑別因子", bold=True, fl="99CCFF"); put(w31, "I2", "佔比", bold=True, fl="99CCFF")
    for r, (n, wgt) in zip((3, 4, 5), [("單一設備耗電量", 0.3), ("單一設備消耗功率", 0.4), ("設備管控評估", 0.3)]):
        put(w31, f"H{r}", n); put(w31, f"I{r}", wgt, fmt="0%")
    put(w31, "H6", "總計"); put(w31, "I6", "=SUM(I3:I5)", fmt="0%")
    put(w31, "H16", "註：管控可為SOP或即時監控")
    for col, wd in zip("ABCDEFGHI", (8, 16, 5, 9, 18, 8, 3, 18, 8)): w31.column_dimensions[col].width = wd

    w32 = wb.create_sheet(_XL_SHEET_32)
    band_table(w32, 3, "設備耗能佔比", "", [(0, 0.0005, 1), (0.0006, 0.0009, 2), (0.001, 0.004, 3), (0.005, 0.0099, 4), (0.01, None, 5)],
               lo_fmt="0.00%", hi_fmt="0.00%")
    band_table(w32, 10, "設備老舊度", "年", [(0, 4, 1), (5, 9, 2), (10, 14, 3), (15, 19, 4), (20, None, 5)])
    band_table(w32, 17, "設備運轉度", "小時", [(0, 1460, 1), (1461, 2920, 2), (2921, 4380, 3), (4381, 5840, 4), (5841, 8760, 5)])
    def band_table_h(ws, r0, title, rows):
        put(ws, f"H{r0-1}", title, bold=True, fl="99CCFF"); put(ws, f"L{r0-1}", "分數", bold=True, fl="99CCFF")
        for i, (lo, hi, lab, sc) in enumerate(rows):
            r = r0 + i
            put(ws, f"H{r}", lo); put(ws, f"I{r}", "~"); put(ws, f"J{r}", hi); put(ws, f"K{r}", lab); put(ws, f"L{r}", sc)
    band_table_h(w32, 3, "能效改善頻率", [(0, 1, "5年內新機", 1), (2, 2, "", 2), (3, 3, "10年以上能效改善1次", 3), (4, 4, "", 4), (5, 5, "10年以上從未改善", 5)])
    band_table_h(w32, 10, "改善執行難易度", [(0, 1, "不會改善", 1), (2, 2, "", 2), (3, 3, "需再評估", 3), (4, 4, "", 4), (5, 5, "可立即改善", 5)])
    put(w32, "H16", "優先改善項目", bold=True, fl="99CCFF"); put(w32, "L16", "級別", bold=True, fl="99CCFF")
    for i, (lo, hi, tag) in enumerate([(0, 1.9, "-"), (2, 2.9, "-"), (3, 3.9, "-"), (4, 5, "I")]):
        r = 17 + i
        put(w32, f"H{r}", lo); put(w32, f"I{r}", "~"); put(w32, f"J{r}", hi); put(w32, f"K{r}", "分"); put(w32, f"L{r}", tag)
    put(w32, "N2", "鑑別因子", bold=True, fl="99CCFF"); put(w32, "O2", "佔比", bold=True, fl="99CCFF")
    for r, (n, wgt) in zip(range(3, 8), [("設備耗能佔比", .15), ("設備老舊度", .3), ("設備運轉度", .05), ("能效改善頻率", .2), ("改善執行難易度", .3)]):
        put(w32, f"N{r}", n); put(w32, f"O{r}", wgt, fmt="0%")
    put(w32, "N8", "總計"); put(w32, "O8", "=SUM(O3:O7)", fmt="0%")
    for col, wd in zip("ABCDEFGHIJKLMNO", (8, 9, 5, 9, 8, 8, 3, 16, 5, 7, 22, 8, 3, 18, 8)): w32.column_dimensions[col].width = wd

    # ── 表4-1～4-5
    names = list(SYSTEM_SHEETS.items())          # [(系統別, 分頁名稱)]
    std_hdr = ["設備名稱", "設備編號", "設備型式/說明", "設備\n部門", "所在棟別", "所在樓層", "消耗功率", "設備數量", "負載率",
               "設備耗電", "運轉時數", "設備年份", "使用年數", "設備耗電量", "耗能佔比", "單一設備耗電量", "能效\n改善頻率",
               "自評重大性", "改善執行難易度", "單一設備\n耗能量", "單一設備消耗功率", "自評重大性", "重大性\n評分",
               "重大能源設備鑑別", "設備\n耗能佔比", "設備\n老舊度", "設備\n運轉度", "能效\n改善頻率", "改善執行難易度",
               "優先改善\n評分", "優先改善項目鑑別", "研提能源管理行動計畫", "制訂能源管理操作規範", "設備管理者",
               "外包商/\n承攬商", "相關變數"]
    std_units = {8: "(kW/台)", 9: "(台)", 10: "(%)", 11: "(kW)", 12: "(hr/年)", 13: "(年)", 14: "(年)", 15: "(kWh/年)",
                 16: "(%)", 17: "(kWh/年)", 18: "(分)", 19: "(分)", 20: "(分)"}     # 欄號（A=1）
    by_sys = {n: [] for n, _ in names}
    for rec in records:
        by_sys.setdefault(rec.get("系統別") if rec.get("系統別") in by_sys else "其他系統", []).append(rec)

    def num(v, default=0.0):
        try: return float(v)
        except Exception: return default
    def txt(v):
        return " ".join(str(v).split()) if v not in (None, "") else None

    totals = {}                                   # 系統別 -> (分頁名稱, 設備耗電量欄字母)
    for sysname, sheet in names:
        lit = sysname == "照明系統"
        ws = wb.create_sheet(sheet)
        ws.sheet_properties.tabColor = "FFFF00"
        hdr = list(std_hdr)
        units = dict(std_units)
        if lit:   # 照明分頁多「容量規格」「安定器型式」兩欄，第 6 欄之後整組右移 2 欄
            hdr[2:3] = ["燈管型式", "容量規格", "安定器型式"]
            units = {(k + 2 if k >= 8 else k): v for k, v in std_units.items()}
        off = 2 if lit else 0
        ncol = len(hdr) + 1                        # 含 A 欄
        # 欄位字母（原始評估表的位置）
        C = {k: L(v + off) for k, v in dict(name=2, code=3, typ=4, dept=5, bldg=6, floor=7, kw=8, qty=9, load=10, kwtot=11,
                                             hrs=12, year=13, age=14, kwh=15, share=16, kwh1=17, freq=18, crit=19, diff=20,
                                             s_kwh=21, s_kw=22, s_crit=23, score=24, seu=25, p_share=26, p_age=27, p_op=28,
                                             p_freq=29, p_diff=30, p_score=31, p_tag=32, plan=33, sop=34, mgr=35, contractor=36,
                                             var=37).items()}
        if lit:   # 照明分頁：型式欄之後多兩欄，故 部門 起整組 +2；上面 off 已處理，但「名稱、編號、型式」不位移
            for k in ("name", "code", "typ"):
                C[k] = L({"name": 2, "code": 3, "typ": 4}[k])
        # 標題列
        for ci, h in enumerate(hdr, start=2):
            col = ("99CCFF" if ci <= 20 + off else "92D050" if ci <= 25 + off else "FFFF00" if ci <= 32 + off else "FF6600")
            for r in (2, 3):
                c = ws.cell(r, ci); c.fill = fill(col); c.alignment = center_wrap; c.border = box
                c.font = Font(name="Times New Roman", size=11 if ci > 32 + off else 12, bold=True)
            ws.cell(2, ci).value = h
            if ci in units: ws.cell(3, ci).value = units[ci]
        ws.merge_cells(start_row=2, start_column=ncol, end_row=3, end_column=ncol)
        auto_cols = [C[k] for k in ("kwtot", "age", "kwh", "share", "kwh1", "s_kwh", "s_kw", "s_crit", "score", "seu",
                                    "p_share", "p_age", "p_op", "p_freq", "p_diff", "p_score", "p_tag")]
        for colL in auto_cols:
            c = ws[f"{colL}1"]; c.value = "自動計算"; c.fill = fill("FFFF00")
            c.font = Font(name="Times New Roman", size=12, color="FF0000"); c.alignment = center
        ws.row_dimensions[1].height = 18.75; ws.row_dimensions[2].height = 68
        ws.row_dimensions[3].height = 32 if lit else 17
        widths = _XL_WIDTH_LIT if lit else _XL_WIDTH_STD
        for ci, wd in enumerate(widths, start=1): ws.column_dimensions[L(ci)].width = wd
        ws.freeze_panes = "D4"

        recs = by_sys.get(sysname, [])
        for i, rec in enumerate(recs):
            r = 4 + i
            qty = num(rec.get("設備數量"), 1.0) or 1.0
            year = rec.get("設備年份")
            try: year = int(float(year))
            except Exception:
                age = rec.get("使用年數")
                try: year = _dt.now().year - int(float(age))
                except Exception: year = None
            vals = {
                C["name"]: txt(rec.get("設備名稱")), C["code"]: txt(rec.get("設備編號")), C["typ"]: txt(rec.get("設備型式")),
                C["dept"]: txt(rec.get("設備部門")), C["bldg"]: txt(rec.get("所在棟別")), C["floor"]: txt(rec.get("所在樓層")),
                # v3.9：功率／運轉時數有算式就寫成 Excel 公式（例如 =8*23*12），沒有就寫數字
                C["kw"]: ("=" + rec["消耗功率算式"]) if _is_const_expr(_norm_expr(rec.get("消耗功率算式"))) else num(rec.get("消耗功率(kW)")),
                C["qty"]: qty, C["load"]: num(rec.get("負載率")),
                C["hrs"]: ("=" + rec["運轉時數算式"]) if _is_const_expr(_norm_expr(rec.get("運轉時數算式"))) else num(rec.get("運轉時數(hr/年)")),
                C["year"]: year,
                C["freq"]: num(rec.get("能效改善頻率"), 3), C["crit"]: num(rec.get("自評重大性"), 3),
                C["diff"]: num(rec.get("改善執行難易度"), 3),
                C["mgr"]: txt(rec.get("設備管理者")), C["contractor"]: txt(rec.get("外包商承攬商")), C["var"]: txt(rec.get("相關變數")),
            }
            g = lambda k: f"{C[k]}{r}"
            f31 = f"'{_XL_SHEET_31A}'"; f32 = f"'{_XL_SHEET_32}'"
            forms = {
                C["kwtot"]: f"={g('kw')}*{g('qty')}*{g('load')}",
                C["age"]: f"=YEAR(TODAY())-{g('year')}" if year is not None else None,
                C["kwh"]: f"={g('kwtot')}*{g('hrs')}",
                C["share"]: f"={g('kwh')}/'{_XL_SHEET_5}'!$C$9",
                C["kwh1"]: f"={g('kwh')}/{g('qty')}",
                C["s_kwh"]: f"=VLOOKUP({g('kwh1')},{f31}!$B$3:$F$7,5,TRUE)",
                C["s_kw"]: f"=VLOOKUP({g('kw')},{f31}!$B$10:$F$14,5,TRUE)",
                C["s_crit"]: f"=VLOOKUP({g('crit')},{f31}!$B$17:$F$21,5,TRUE)",
                C["score"]: f"={f31}!$I$3*{g('s_kwh')}+{f31}!$I$4*{g('s_kw')}+{f31}!$I$5*{g('s_crit')}",
                C["seu"]: f"=VLOOKUP({g('score')},{f31}!$B$24:$F$27,5,TRUE)",
                C["p_share"]: f"=VLOOKUP({g('share')},{f32}!$B$3:$F$7,5,TRUE)",
                C["p_age"]: f"=VLOOKUP({g('age')},{f32}!$B$10:$F$14,5,TRUE)" if year is not None else None,
                C["p_op"]: f"=VLOOKUP({g('hrs')},{f32}!$B$17:$F$21,5,TRUE)",
                C["p_freq"]: f"=VLOOKUP({g('freq')},{f32}!$H$3:$L$7,5,TRUE)",
                C["p_diff"]: f"=VLOOKUP({g('diff')},{f32}!$H$10:$L$14,5,TRUE)",
                C["p_score"]: (f"={f32}!$O$3*{g('p_share')}+{f32}!$O$4*{g('p_age')}+{f32}!$O$5*{g('p_op')}"
                               f"+{f32}!$O$6*{g('p_freq')}+{f32}!$O$7*{g('p_diff')}") if year is not None else None,
                C["p_tag"]: f"=VLOOKUP({g('p_score')},{f32}!$H$17:$L$20,5,TRUE)" if year is not None else None,
            }
            inputs_filled = {C["name"], C["code"], C["typ"], C["dept"], C["bldg"], C["floor"], C["kw"], C["qty"], C["load"],
                             C["hrs"], C["year"]}
            fmts = {C["load"]: "0%", C["share"]: "0.00%", C["score"]: "0.0", C["seu"]: "0.0", C["p_score"]: "0.0", C["p_tag"]: "0.0"}
            fills = {}
            for k in ("s_kwh", "s_kw", "s_crit", "score"): fills[C[k]] = "EDF7E1"
            fills[C["seu"]] = "92D050"
            for k in ("p_share", "p_age", "p_op", "p_freq", "p_diff", "p_score"): fills[C[k]] = "FFFFCC"
            fills[C["p_tag"]] = "FFFF00"
            for ci in range(2, ncol + 1):
                colL = L(ci); c = ws.cell(r, ci)
                v = vals.get(colL, forms.get(colL))
                c.value = v
                c.font = f12; c.border = box
                c.alignment = center_wrap if colL in (C["dept"], C["qty"], C["hrs"], C["year"], C["kwh"], C["kwh1"], C["kwtot"], C["age"], C["mgr"], C["contractor"], C["var"], C["typ"]) else center
                if colL in fmts: c.number_format = fmts[colL]
                if colL in fills: c.fill = fill(fills[colL])
                elif colL in inputs_filled: c.fill = fill("E2EFDA")
            ws.row_dimensions[r].height = 18.75
        last = max(4, 3 + len(recs))
        ws.auto_filter.ref = f"A2:{L(ncol)}{last}"
        totals[sysname] = (sheet, C["kwh"], last)

    # ── 表5：各系統推算耗電量與全廠推算總用電量（耗能佔比的分母 C9）
    w5 = wb.create_sheet(_XL_SHEET_5)
    put(w5, "B2", "系統別", bold=True, fl="99CCFF"); put(w5, "C2", "推算年耗電量(kWh)", bold=True, fl="99CCFF")
    put(w5, "D2", "佔全廠比例", bold=True, fl="99CCFF")
    for i, (sysname, (sheet, kcol, last)) in enumerate(totals.items()):
        r = 4 + i
        put(w5, f"B{r}", sysname)
        put(w5, f"C{r}", f"=SUM('{sheet}'!{kcol}4:{kcol}{max(last, 4)})", fmt="#,##0")
        put(w5, f"D{r}", f"=IF($C$9=0,0,C{r}/$C$9)", fmt="0.0%")
    put(w5, "B9", "全廠推算總用電量", bold=True); put(w5, "C9", "=SUM(C4:C8)", fmt="#,##0", bold=True)
    put(w5, "B11", "說明：這是各系統設備『功率×數量×負載率×運轉時數』的加總；各設備的耗能佔比以它為分母。")
    w5.column_dimensions["A"].width = 4; w5.column_dimensions["B"].width = 22; w5.column_dimensions["C"].width = 20; w5.column_dimensions["D"].width = 14

    # ── 匯出說明
    n_all = sum(len(v) for v in by_sys.values())
    lines = [
        ("永寬化學 ISO 50001 重大能源使用設備評估表（由系統匯出）", True),
        (f"匯出時間：{_dt.now():%Y-%m-%d %H:%M}　設備總數：{n_all} 台", False),
        ("分頁：表3-1a、表3-2（評分查表）、表4-1 到 表4-5（各系統設備）、表5（全廠推算總用電量）。", False),
        ("輸入欄位（淺綠底）是數值，計算欄位是與原始評估表相同的公式；在 Excel 中修改輸入值，分數會自動重算。", False),
        ("耗能佔比的分母採用本檔「表5」的全廠推算總用電量（原始檔的公式引用外部活頁簿，數值過期）。", False),
        ("公式沒有預先算好的快取值：請用 Excel 或 LibreOffice 開啟；部分預覽程式（手機、郵件預覽）可能顯示空白。", False),
        ("不含設備照片。「研提能源管理行動計畫」「制訂能源管理操作規範」兩欄系統未記錄，輸出為空白。", False),
    ]
    for i, (t, b) in enumerate(lines, start=1):
        c = ws0.cell(i, 1); c.value = t; c.font = Font(name="Times New Roman", size=14 if b else 12, bold=b)
    ws0.column_dimensions["A"].width = 110

    bio = io.BytesIO(); wb.save(bio)
    return bio.getvalue()


def all_calc():
    rows = []
    seen_keys = set()
    for rec in st.session_state["db"]:
        r = dict(rec)
        # 去除完全相同的重複記錄（相同系統+名稱+編號+棟別+樓層+部門+負載率+時數）
        dedup_key = (
            str(r.get("系統別","")), str(r.get("設備名稱","")),
            str(r.get("設備編號","")), str(r.get("所在棟別","")),
            str(r.get("所在樓層","")), str(r.get("設備部門","")),
            str(r.get("負載率","")), str(r.get("運轉時數(hr/年)","")),
            str(r.get("消耗功率(kW)",""))
        )
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        kwh, sc, seu = calc_row(r)
        r.update({"_kwh": kwh, "_sc": sc, "_seu": seu})
        r.update(calc_priority(r, kwh))
        rows.append(r)
    return rows

# ─────────────────────────────────────────────────────────────────────────────
# 6. Sidebar
# ─────────────────────────────────────────────────────────────────────────────
# 廠內「永寬化學-能源管理系統」（DIAEnergie：電表／溫濕度平面圖、歷史資料查詢）。這是內網位址，
# 只有連在廠內網路的電腦點得開；從外網開 app 時點了會連不上，屬正常現象。
# 該系統是網頁表單登入，無法用網址帶帳密自動登入，所以按鈕只開啟網址，登入請用瀏覽器的儲存密碼。
ENERGY_MGMT_URL = "http://192.168.1.32/ExePage.aspx"

_HDR_DEFAULTS = {
    "hdr_company": "永寬化學股份有限公司",
    "hdr_system":  "重大能源使用設備 (SEUs) 網頁版管理系統",
    "hdr_info":    "系統邊界：雲林縣斗六市榴南里\n樓地板面積：12,378.27 ㎡　｜　ISO 50001:2018",   # 資訊列可多行
}

def _hdr_texts(src=None):
    """取得橫幅三行文字（src 給 dict 時用它，否則用目前的版面設定）；空白一律改回預設"""
    src = st.session_state.get("fmt", {}) if src is None else src
    return {k: (str(src.get(k) or "").strip() or v) for k, v in _HDR_DEFAULTS.items()}

def _banner_html(t):
    e = _html.escape
    # 資訊列每一行（輸入框裡按 Enter）在橫幅換一行；空行略過（空行會讓 HTML 區塊斷掉）
    _info_html = "<br>".join(e(ln.strip()) for ln in str(t["hdr_info"]).replace("\r\n", "\n").split("\n") if ln.strip())
    return f"""
<div style='background:#f8fafc;padding:16px 22px;border-radius:10px;
            border-left:5px solid #1a3a5c;margin-bottom:18px'>
  <h1 style='margin:0;color:#1a3a5c;font-size:22px'>{e(t["hdr_company"])}</h1>
  <h3 style='margin:5px 0 0;color:#475569;font-size:14px;font-weight:normal'>
    {e(t["hdr_system"])}
  </h3>
  <p style='margin:6px 0 0;color:#64748b;font-size:11px;line-height:1.6'>
    {_info_html}
  </p>
</div>
"""


def _sidebar_info_html(t):
    """側邊欄用：公司名稱＋可展開的系統資訊（<details> 由瀏覽器展開收合，不會讓頁面重跑）"""
    e = _html.escape
    # 側邊欄較窄：資訊列裡用「｜」隔開的項目也各自換行，避免折行折在奇怪的位置
    _raw = str(t["hdr_info"]).replace("\r\n", "\n").replace("｜", "\n").replace("|", "\n")
    _lines = [e(t["hdr_system"])] + [e(ln.strip()) for ln in _raw.split("\n") if ln.strip()]
    return f"""
<div style='border-top:1px solid rgba(255,255,255,.15);margin-top:2px;padding-top:10px;text-align:center'>
  <div style='font-size:14px;font-weight:600;color:#fff'>{e(t["hdr_company"])}</div>
</div>
<details style='margin:8px 0 4px;border:1px solid rgba(255,255,255,.2);border-radius:8px;padding:6px 10px'>
  <summary style='cursor:pointer;color:#c9d6e5;font-size:13px'>ℹ️ 系統資訊</summary>
  <div style='color:#a8bdd4;font-size:12px;line-height:1.65;margin-top:6px'>{"<br>".join(_lines)}</div>
</details>
"""

with st.sidebar:
    st.markdown("""
    <div style='text-align:center;padding:14px 0 10px'>
      <div style='font-size:34px'>⚡</div>
      <div style='font-size:20px;font-weight:800;color:#fff'>永寬化學</div>
      <div style='font-size:15px;font-weight:500;color:#94a3b8;margin-top:4px'>ISO 50001 能源管理平台</div>
    </div>
    """, unsafe_allow_html=True)
    st.markdown(_sidebar_info_html(_hdr_texts()), unsafe_allow_html=True)   # v3.10（I2）
    st.divider()

    st.markdown("**🔐 系統權限**")
    if not st.session_state["logged_in"]:
        st.caption("預設唯讀。輸入密碼解鎖修改功能。")
        pwd = st.text_input("管理員密碼", type="password", key="pwd")
        if st.button("🔓 驗證並解鎖", use_container_width=True):
            if pwd == ADMIN_PASSWORD:
                st.session_state["logged_in"] = True
                log_activity("登入", "管理員登入成功")
                st.rerun()
            else:
                log_activity("登入失敗", "密碼錯誤")
                st.error("密碼錯誤！")
    else:
        st.success("✅ 高級系統管理員")
        if st.button("🔒 登出並鎖定", use_container_width=True):
            st.session_state.update(logged_in=False, edit_mode=False)
            st.rerun()

    st.divider()

    if st.session_state["logged_in"]:
        mode = st.radio(
            "操作模式",
            ["觀看模式（唯讀）", "修改模式（開放編輯）"],
            index=0
        )
        st.session_state["edit_mode"] = "修改" in mode
    else:
        st.session_state["edit_mode"] = False

    st.divider()

    st.markdown("**📋 功能選單**")
    # v3.8：選單分三組（一般功能／📈 能源基線追蹤／🔒 管理員），各是一個 radio；
    # 點了某一組時把另外兩組清成未選，目前選取的頁面記在 menu_sel。
    _MENU_MAIN = ["全廠能耗儀表板", "設備盤查與照片管理", "評分標準說明", "能源換算與排放數據", "每日負載分析"]
    _MENU_ENB = [f"能源基線追蹤-{ENB_ITEMS[k]}" for k in ("unit", "plant", "mixer", "grinder")]
    _MENU_ADMIN = ["從Excel重新載入", "版面格式設定", "能源基線資料管理"]
    _groups = {"menu_main": _MENU_MAIN, "menu_enb": _MENU_ENB}
    if st.session_state["logged_in"]:
        _groups["menu_admin"] = _MENU_ADMIN
    _sel = st.session_state.get("menu_sel", _MENU_MAIN[0])
    if not any(_sel in opts for opts in _groups.values()):      # 例如登出後原本停在管理員頁
        _sel = _MENU_MAIN[0]
    st.session_state["menu_sel"] = _sel

    def _menu_pick(gk):
        v = st.session_state.get(gk)
        if v:
            st.session_state["menu_sel"] = v
            for other in ("menu_main", "menu_enb", "menu_admin"):
                if other != gk:
                    st.session_state[other] = None

    for _gk, _opts in _groups.items():
        if _gk == "menu_enb":
            st.markdown("<div style='font-size:0.8em;color:#93c5fd;font-weight:600;margin:14px 0 6px'>📈 能源基線追蹤</div>",
                        unsafe_allow_html=True)
        elif _gk == "menu_admin":
            st.markdown("<div style='font-size:0.8em;color:#93c5fd;font-weight:600;margin:14px 0 6px'>🔒 管理員</div>",
                        unsafe_allow_html=True)
        _lbl = (lambda x: x.replace("能源基線追蹤-", "")) if _gk == "menu_enb" else (lambda x: x)
        if st.session_state.get(_gk) not in _opts:            # 第一次建立或選項變動：依目前頁面設定初值
            st.session_state[_gk] = _sel if _sel in _opts else None
        st.radio(_gk, _opts, key=_gk, format_func=_lbl, label_visibility="collapsed",
                 on_change=_menu_pick, args=(_gk,))
    menu = st.session_state["menu_sel"]

    with st.container(key="energy_link_box"):
        st.link_button("🌡️ 永寬能源管理系統（廠內網路）", ENERGY_MGMT_URL, use_container_width=True,
                       help="開啟廠內電表／溫濕度平面圖與歷史資料查詢，需連在廠內網路才能開啟")

    st.divider()
    db_count = len(st.session_state["db"])
    st.caption(f"資料庫：{db_count} 台設備")
    st.caption(f"更新：{datetime.now().strftime('%Y/%m/%d %H:%M')}")
    # 資料來源：畫面上這份資料是從哪裡來的；管理員另外會看到「尚未上傳」與「雲端缺照片」提醒。
    # 側邊欄在頁面最上面就畫完了，而「上傳／下載」按鈕在頁面後面才執行，所以這一塊畫在一個預留位置裡，
    # 按鈕執行完會呼叫 _draw_sidebar_status() 重畫，不用等下一次操作才更新。
    _status_ph = st.empty()

def _draw_sidebar_status():
    # 整塊狀態只用「一個」markdown 元素畫進預留位置：重畫時新舊元素一對一替換，不會殘留舊的提醒。
    _src = st.session_state.get("data_source", "local")
    _lab, _col = {"cloud": ("☁️ 雲端" + (f"（已核對 {_fmt_equip_version(st.session_state.get('cloud_version'))} 版）"
                             if _fmt_equip_version(st.session_state.get("cloud_version")) else ""), "#1D9E75"), "local": ("💾 本地存檔", "#BA7517"), "builtin": ("📦 內建資料", "#E24B4A"),
                  "excel": ("📄 Excel 載入", "#378ADD"), "backup": ("🗂️ 備份還原", "#378ADD")}.get(_src, ("？ 未知", "#888888"))
    _html = (f"<div style='font-size:13px;color:#cbd9e8;margin:2px 0'>資料來源：<span style='background:{_col};color:#fff;"
             f"border-radius:10px;padding:1px 8px'>{_lab}</span></div>")
    if st.session_state.get("logged_in"):
        _notes = []
        _pend = _pending_changes(st.session_state["db"], st.session_state.get("synced_sigs"))
        if _pend is None:
            _notes.append("尚未與雲端核對" + ("（不確定是否已上傳）" if _src == "local" else ""))
        elif _pend > 0:
            _notes.append(f"有修改尚未上傳（{_pend} 項）")
        _cv = st.session_state.get("cloud_verify")
        if _cv and _cv.get("missing"):
            _notes.append(f"雲端缺少 {_cv['missing']} 張照片")
        for _n in _notes:
            _html += (f"<div style='background:#BA7517;color:#fff;border-radius:6px;padding:4px 8px;font-size:12px;"
                      f"margin-top:4px'>🟠 {_n}</div>")
    _status_ph.markdown(_html, unsafe_allow_html=True)

_draw_sidebar_status()

# ─────────────────────────────────────────────────────────────────────────────
# 7. 頂部標題 + 模式橫幅
# ─────────────────────────────────────────────────────────────────────────────
# 三行文字可在「版面格式設定」頁編輯（存在 fmt：hdr_company／hdr_system／hdr_info），套用所有分頁；
# 沒設定或清空時用預設文字。注意：資訊列只是文字，儀表板「廠區樓地板面積」數字用的是 FLOOR_AREA，不會連動。
# v3.10（I2）：頂部公司資訊卡拿掉（所有分頁內容往上移），改在側邊欄標題下方顯示公司名稱，
# 其餘（系統名稱、資訊列）收在可展開的「ℹ️ 系統資訊」。文字一樣在「版面格式設定」頁編輯（hdr_* 設定）。

# 啟動時雲端連不上（v3.7）：所有人都看得到的紅框＋「重新連線雲端」按鈕，不再只對管理員顯示文字提醒。
# 畫面暫時顯示內建資料供瀏覽；重試成功就換成雲端資料，失敗就留在原狀並顯示原因。
# - 沒登入的人按：只更新自己的畫面，不寫伺服器共用存檔（避免蓋掉管理員還沒上傳的編輯）、不記操作日誌（日誌一律記成「管理員」）
# - 冷卻時間：每次重試後 60 秒內不能再按，避免連按一直下載全部照片、耗用 Supabase 流量
if _cr_msg := st.session_state.pop("cloud_retry_flash", None):
    st.success(_cr_msg)
if st.session_state.get("cloud_offline"):
    with st.container(border=True):
        st.error("⚠️ **雲端連線失敗**：目前畫面是程式內建的舊資料，**不含雲端的照片與最近的修改**。"
                 "請先不要編輯，也不要上傳到 Supabase。按下方按鈕重新連線雲端。")
        import time as _time
        _RETRY_COOLDOWN_S = 60
        _wait = int(_RETRY_COOLDOWN_S - (_time.time() - st.session_state.get("cloud_retry_at", 0)))
        _rc1, _rc2 = st.columns([1, 3], vertical_alignment="center")
        if _rc1.button("🔄 重新連線雲端" if _wait <= 0 else f"⏳ 請 {_wait} 秒後再試", type="primary",
                       use_container_width=True, key="cloud_retry", disabled=_wait > 0):
            st.session_state["cloud_retry_at"] = _time.time()
            with st.spinner("重新連線雲端並下載設備資料（含照片）…"):
                _rv, _ = get_cloud_equip_version()
                _rd, _re = pull_equipment_from_supabase()
            if _rd:
                st.session_state["db"] = _rd
                st.session_state["data_source"] = "cloud"
                st.session_state["synced_sigs"] = _sync_sigs(_rd)
                st.session_state["cloud_version"] = _rv
                st.session_state.pop("cloud_offline", None)
                st.session_state.pop("cloud_retry_err", None)
                if st.session_state.get("logged_in"):          # 只有管理員才寫入共用存檔與操作日誌
                    save_json(_rd, mark_dirty=False)
                    save_equip_meta(_rv if _photos_complete() else None)
                    log_activity("重新連線雲端", f"已從雲端載入 {len(_rd)} 台設備")
                _miss = st.session_state.get("cloud_photo_missing")
                st.session_state["cloud_retry_flash"] = (f"✅ 已重新連上雲端，載入 {len(_rd)} 台設備。"
                                                         + (f"（有 {_miss} 張照片沒能下載，可再按「從 Storage 依檔名補回照片」）" if _miss else ""))
                st.rerun()
            else:
                st.session_state["cloud_retry_err"] = f"{datetime.now().strftime('%H:%M:%S')} 重試失敗：{_re or '雲端沒有資料'}"
                st.rerun()                                         # 重畫一次，按鈕才會顯示冷卻倒數
        _rc2.caption((st.session_state.get("cloud_retry_err") or f"啟動時的錯誤：{st.session_state['cloud_offline']}")
                     + ("。為避免重複下載全部照片，每次重試後要等 60 秒才能再按" if _wait > 0 else "")
                     + "。也可以稍後關掉分頁重新開啟，或在 Streamlit 按 Reboot app。")

# v3.7：開網頁時伺服器存檔有「尚未上傳的修改」→ 畫面改用雲端版；只提醒管理員，可選擇載入本地存檔繼續編輯
if st.session_state.get("logged_in") and st.session_state.get("local_dirty_pending"):
    with st.container(border=True):
        st.warning(f"⚠️ 伺服器上有一份**尚未上傳到雲端的修改**（本地存檔，最後修改 {st.session_state['local_dirty_pending']}）。"
                   "目前畫面是雲端版；要繼續編輯那份修改，請按下方按鈕載入，編輯完記得上傳到 Supabase。"
                   "若不需要那份修改，直接在雲端版上作業並上傳即可（上傳後那份未上傳的修改就會被取代）。")
        if st.button("📂 載入本地存檔（含未上傳的修改）", key="load_dirty_local"):
            _ld = load_json()
            if _ld is not None:
                st.session_state["db"] = _ld
                st.session_state["data_source"] = "local"      # synced_sigs 維持雲端版 → 側邊欄會顯示有幾項修改尚未上傳
                st.session_state.pop("local_dirty_pending", None)
                log_activity("載入本地存檔", f"載入尚未上傳的本地存檔（{len(_ld)} 台）")
                st.rerun()
            else:
                st.error("❌ 找不到本地存檔（可能伺服器剛重新啟動過）。")
                st.session_state.pop("local_dirty_pending", None)

if st.session_state.get("logged_in"):
    if st.session_state.get("cloud_offline"):
        pass   # 已在上方紅框提醒（所有人都看得到）
    elif st.session_state.get("cloud_photo_missing"):
        st.info(f"ℹ️ 有 {st.session_state['cloud_photo_missing']} 張照片沒能從雲端下載（網路逾時或雲端檔案不存在）。"
                "可到「從Excel重新載入」頁按「從 Storage 依檔名補回照片」。")

if st.session_state["edit_mode"]:
    st.markdown('<div class="mode-edit">✏️ <b>修改模式已啟用</b>：可新增設備、編輯數據、上傳照片。</div>',
                unsafe_allow_html=True)
# 唯讀模式不再顯示橫幅（側邊欄的「唯讀保護中」提示也已拿掉）；只有修改模式才顯示上面的警示橫幅。
st.markdown("")

# ─────────────────────────────────────────────────────────────────────────────
# Excel 檔案存在檢查
# ─────────────────────────────────────────────────────────────────────────────
if not os.path.exists(EXCEL_FILE) and len(st.session_state["db"]) == 0:
    st.warning("⚠️ 未偵測到 Excel 檔案，已載入內建示範資料。如需載入完整資料請將 Excel 放於同一資料夾。")

# ─────────────────────────────────────────────────────────────────────────────
# ── 頁面一：全廠能耗儀表板
# ─────────────────────────────────────────────────────────────────────────────
def _rerun_detail():
    """設備詳情現在放在彈出視窗（fragment）裡：視窗內的操作（旋轉照片、刪除確認…）
    只重跑視窗本身，視窗才不會被關掉。萬一不是在視窗內被呼叫，退回整頁重跑。"""
    try:
        st.rerun(scope="fragment")
    except Exception:
        st.rerun()

def kwh_calc_block(src, key, title="⚡ 耗電量計算（功率、年運轉時數可輸入算式，例如 8*23*12）"):
    """v3.9：耗電量計算區。放在表單外面，離開欄位（或按 Enter）就即時更新年耗電量。
    src：初值來源（設備 dict）；key：這組輸入框的識別字。回傳 {kw, kw_expr, qty, load, hrs, hrs_expr, err}。
    初值只在第一次顯示、或來源設備的數值改變時（例如存檔後）才重設，打到一半的內容不會被蓋掉。"""
    ks = {k: f"kc_{k}_{key}" for k in ("kw", "qty", "load", "hrs", "sig")}
    sig = (_expr_display(src, "消耗功率(kW)"), _sf(src.get("設備數量")), _sf(src.get("負載率")), _expr_display(src, "運轉時數(hr/年)"))
    # 修正（v3.10）：切到別的頁面時 Streamlit 會清掉輸入框的值，但 sig（非輸入框）還在，
    # 原本只比對 sig 會誤以為「已帶過初值」，再打開同一台設備時輸入框變成空白／最小值。
    # 所以輸入框的值只要有一個不見了，也要重新帶入初值。
    if st.session_state.get(ks["sig"]) != sig or any(ks[k] not in st.session_state for k in ("kw", "qty", "load", "hrs")):
        st.session_state[ks["kw"]] = sig[0]
        st.session_state[ks["qty"]] = int(sig[1] or 1) if (sig[1] or 1) >= 1 else 1
        st.session_state[ks["load"]] = min(max(float(sig[2] if sig[2] is not None else 0.8), 0.1), 1.0)
        st.session_state[ks["hrs"]] = sig[3]
        st.session_state[ks["sig"]] = sig
    with st.container(border=True):
        st.markdown("**" + title.replace("*", "\\*") + "**")   # 跳脫 *，否則 8*23*12 會被 Markdown 當成斜體而顯示成 82312
        c1, c2, c3, c4 = st.columns(4)
        kw_s = c1.text_input("消耗功率(kW)", key=ks["kw"], help="可輸入數字或算式，例如 5*0.745（HP 換算 kW）、110*15/1000")
        qty = c2.number_input("設備數量", min_value=1, step=1, key=ks["qty"])
        load = c3.slider("負載率", 0.1, 1.0, step=0.05, key=ks["load"])
        hrs_s = c4.text_input("年運轉時數", key=ks["hrs"], help="可輸入數字或算式，例如 8*23*12（每日 8 小時 × 每月 23 天 × 12 個月）")
        kw, kw_expr, e1 = parse_num_expr(kw_s)
        hrs, hrs_expr, e2 = parse_num_expr(hrs_s)
        for col, v, ex, er in ((c1, kw, kw_expr, e1), (c4, hrs, hrs_expr, e2)):
            if er:
                col.markdown(f"<div style='color:#dc2626;font-size:0.82em'>⚠️ {er}</div>", unsafe_allow_html=True)
            elif ex:
                col.markdown(f"<div style='color:#16a34a;font-size:0.82em'>＝ {v:,.6g}</div>", unsafe_allow_html=True)
        err = e1 or e2
        if not err and (kw is None or hrs is None):
            err = "請輸入消耗功率與年運轉時數"
        if err:
            st.markdown(f"<div style='color:#dc2626'>年耗電量無法計算：{err}</div>", unsafe_allow_html=True)
        else:
            kwh = kw * qty * load * hrs
            st.markdown(
                f"<div style='background:#f0fdf4;border:1px solid #86efac;border-radius:6px;padding:6px 10px;color:#166534'>"
                f"年耗電量（自動計算）<b style='font-size:1.15em'>{kwh:,.0f} kWh</b>　"
                f"<span style='font-size:0.85em'>＝ {kw:,.6g} kW × {qty} 台 × 負載率 {load:g} × {hrs:,.6g} hr</span></div>",
                unsafe_allow_html=True)
    return {"kw": kw, "kw_expr": kw_expr, "qty": qty, "load": load, "hrs": hrs, "hrs_expr": hrs_expr, "err": err,
            "_keys": ks}

def kwh_calc_values(c):
    """把耗電量計算區的結果轉成要存進設備資料的欄位"""
    return {"消耗功率(kW)": c["kw"], "設備數量": c["qty"], "負載率": c["load"], "運轉時數(hr/年)": c["hrs"],
            "消耗功率算式": c["kw_expr"], "運轉時數算式": c["hrs_expr"]}

def score_preview_block(src, key, calc):
    """v3.10（S2）：修改模式的「評分即時試算」區，放在「耗電量計算」區下面、表單外面。
    手動輸入：設備年份、自評重大性、能效改善頻率、改善執行難易度（初值取自設備目前的值，沒填過的自評用 3 分）；
    自動帶入：年耗電量（取自耗電量計算區）、使用年數、各因子級距分數、加權小計、重大性評分／優先改善評分與 A／I 級判定。
    級距與權重和 calc_row／calc_priority 完全相同；這裡只顯示試算，要按表單的「儲存變更」才會存檔。
    回傳 {year, crit, freq, diff}。"""
    _now = datetime.now().year
    ks = {k: f"sp_{k}_{key}" for k in ("yr", "cr", "fq", "df", "sig")}
    sig = (src.get("設備年份"), src.get("自評重大性"), src.get("能效改善頻率"), src.get("改善執行難易度"))
    # 第一次顯示、存檔後資料變了、或輸入框的值被 Streamlit 清掉（切換頁面後）才重設初值，打到一半不會被蓋掉
    if st.session_state.get(ks["sig"]) != sig or any(ks[k] not in st.session_state for k in ("yr", "cr", "fq", "df")):
        try:
            _y = int(float(sig[0]))
        except (TypeError, ValueError):
            _y = _now
        st.session_state[ks["yr"]] = min(max(_y, 1980), _now)
        for k, v in (("cr", sig[1]), ("fq", sig[2]), ("df", sig[3])):
            try:
                st.session_state[ks[k]] = min(max(int(float(v)), 1), 5)
            except (TypeError, ValueError):
                st.session_state[ks[k]] = 3
        st.session_state[ks["sig"]] = sig
    with st.container(border=True):
        st.markdown("**📐 評分即時試算（依評分標準自動代入，按下方「儲存變更」才會存檔）**")
        c1, c2, c3, c4 = st.columns(4)
        yr = c1.number_input("設備年份", min_value=1980, max_value=_now, step=1, key=ks["yr"])
        cr = c2.slider("自評重大性", 1, 5, key=ks["cr"])
        fq = c3.slider("能效改善頻率（1=5年內新機，5=10年以上從未改善）", 1, 5, key=ks["fq"])
        dfv = c4.slider("改善執行難易度（1=不會改善，5=可立即改善）", 1, 5, key=ks["df"])
        if calc.get("err"):
            st.markdown(f"<div style='color:#dc2626'>年耗電量無法計算，評分暫停試算：{calc['err']}</div>", unsafe_allow_html=True)
        else:
            kw, hrs = calc["kw"], calc["hrs"]
            kwh = kw * calc["qty"] * calc["load"] * hrs
            age = _now - int(yr)
            pct = kwh / TOTAL_KWH * 100 if TOTAL_KWH else 0
            a1, a2 = score_consumption(kwh), score_power(kw)
            i1, i2, i3 = score_energy_share(kwh, TOTAL_KWH), score_age(age), score_operation(hrs)
            sa = round(a1 * 0.3 + a2 * 0.4 + cr * 0.3, 2)
            si = round(i1 * 0.15 + i2 * 0.30 + i3 * 0.05 + fq * 0.20 + dfv * 0.30, 2)
            def _tbl(rows, total_lbl, total, tag):
                hl = "background:#fcebeb;color:#991b1b;font-weight:700" if total >= 4.0 else "font-weight:700"
                return pd.DataFrame({
                    "鑑別因子": [r_[0] for r_ in rows] + [total_lbl],
                    "數值":     [r_[1] for r_ in rows] + [""],
                    "分數":     [r_[2] for r_ in rows] + [f"<span style='{hl};padding:0 6px;border-radius:6px'>{tag}</span>"],
                    "權重":     [f"{r_[3]:.0%}" for r_ in rows] + [""],
                    "小計":     [f"{r_[2] * r_[3]:.2f}" for r_ in rows] + [f"<span style='{hl};padding:0 6px;border-radius:6px'>{total:.2f}</span>"],
                })
            t1, t2 = st.columns(2)
            with t1:
                st.caption("重大能源使用鑑別（A 級，總分 ≥ 4）")
                centered_table(_tbl([("單一設備耗能量", f"{kwh:,.0f} kWh", a1, 0.30),
                                     ("單一設備消耗功率", f"{kw:,.6g} kW", a2, 0.40),
                                     ("自評重大性", "自評", cr, 0.30)],
                                    "重大性評分", sa, "⭐ A 級" if sa >= 4.0 else "一般設備"), context="equip")
            with t2:
                st.caption("優先改善項目鑑別（I 級，總分 ≥ 4）")
                centered_table(_tbl([("設備耗能估比", f"{pct:.2f}%", i1, 0.15),
                                     ("設備老舊度", f"{age} 年（{_now}−{int(yr)}）", i2, 0.30),
                                     ("設備運轉度", f"{hrs:,.6g} hr", i3, 0.05),
                                     ("能效改善頻率", "自評", fq, 0.20),
                                     ("改善執行難易度", "自評", dfv, 0.30)],
                                    "優先改善評分", si, "🔧 I 級" if si >= 4.0 else "一般設備"), context="equip")
            st.caption(f"耗能估比的分母為全廠年總用電 {TOTAL_KWH:,.0f} kWh。")
    return {"year": int(yr), "crit": int(cr), "freq": int(fq), "diff": int(dfv)}

def _render_equipment_detail(r, db_idx, loop_idx):
    d1, d2, d3, d4 = st.columns(4)
    d1.metric("消耗功率",   f"{r.get('消耗功率(kW)','')} kW")
    d2.metric("年運轉時數", f"{float(r.get('運轉時數(hr/年)') or 0):,.0f} hr")
    d3.metric("使用年數",   f"{int(r.get('使用年數') or 0)} 年")
    d4.metric("重大性評分", r["_sc"])
    col_info, col_photo = st.columns([1, 2.5])
    with col_info:
        load_pct = f"{float(r.get('負載率',0))*100:.0f}%" if r.get('負載率') else "—"
        import html as _h
        # 使用者輸入的文字先壓掉換行與多餘空白、並跳脫 < > &，避免弄壞下面的 HTML 表格
        _c = lambda v: _h.escape(" ".join(str(v if v is not None else "—").split())) or "—"
        info_df = pd.DataFrame({
            "欄位": ["部門", "棟別/樓層", "型式說明", "數量", "負載率", "設備年份",
                    "管理者", "外包商", "年耗電量", "SEU 鑑別"],
            "資料": [
                _c(r.get('設備部門','—')),
                f"{_c(r.get('所在棟別','—'))} / {_c(r.get('所在樓層','—'))}",
                _c(r.get('設備型式','—')),
                f"{r.get('設備數量','—')} 台",
                load_pct,
                r.get('設備年份','—'),
                _c(r.get('設備管理者','—')),
                _c(r.get('外包商承攬商','—')),
                f"{r['_kwh']:,.0f} kWh",
                '⭐ A 級' if r["_seu"]=='A' else '一般設備',
            ],
        })
        centered_table(info_df, context="equip")
    with col_photo:
        # 沒有照片時的呈現規則：只有管理員解鎖後才看得到「尚未上傳」的虛線提示框（知道缺什麼、
        # 好去補）；一般人看到的畫面不放任何空框或提示，沒有照片的位置直接留白，
        # 該設備完全沒有照片時連「設備影像」標題也不顯示。
        _is_admin = bool(st.session_state.get("edit_mode"))
        _any_photo = bool(r.get("外觀照片") or r.get("銘牌照片") or r.get("銘牌照片2") or (
            db_idx is not None and any(st.session_state["db"][db_idx].get(k)
                                       for k in ("外觀照片", "銘牌照片", "銘牌照片2"))))
        # v3.10（N2）：非修改模式（含訪客）且只有銘牌照片（沒有外觀照片、也沒有第 2 張銘牌照片）時，
        # 不顯示「設備影像」標題，銘牌照片改成約 8 成寬置中，避免照片擠在右邊、左邊留一塊空白。
        _pget = lambda k: r.get(k) or (st.session_state["db"][db_idx].get(k) if db_idx is not None else None)
        _np_only = (not _is_admin) and bool(_pget("銘牌照片")) and not _pget("外觀照片") and not _pget("銘牌照片2")
        if (_is_admin or _any_photo) and not _np_only:
            st.markdown("**📷 設備影像**")

        rot_key1 = f"rot_p1_{loop_idx}_{db_idx if db_idx is not None else 0}"
        rot_key2 = f"rot_p2_{loop_idx}_{db_idx if db_idx is not None else 0}"
        rot_key3 = f"rot_p3_{loop_idx}_{db_idx if db_idx is not None else 0}"
        if rot_key1 not in st.session_state: st.session_state[rot_key1] = 0
        if rot_key2 not in st.session_state: st.session_state[rot_key2] = 0
        if rot_key3 not in st.session_state: st.session_state[rot_key3] = 0

        def _remove_photo_ui(photo_key, suffix, tag, rot_key):
            """照片下方的「移除照片」鍵（僅修改模式）：按下後要再按一次「確定」才真的移除，
            同時刪除 Storage 裡的對應檔案（檔名規則與上傳一致）。"""
            if db_idx is None:
                return
            flag = f"confirm_rm_{tag}_{loop_idx}_{db_idx}"
            if not st.session_state.get(flag):
                if st.button("🗑️ 移除照片", key=f"rm_{tag}_{loop_idx}_{db_idx}", use_container_width=True):
                    st.session_state[flag] = True
                    _rerun_detail()
            else:
                st.warning("確定移除這張照片？")
                c_yes, c_no = st.columns(2)
                with c_yes:
                    if st.button("確定", key=f"rm_yes_{tag}_{loop_idx}_{db_idx}", type="primary", use_container_width=True):
                        rec = st.session_state["db"][db_idx]
                        code = str(rec.get("設備編號") or f"NOID_{db_idx}").strip() or f"NOID_{db_idx}"
                        rec[photo_key] = None
                        save_json(st.session_state["db"])
                        cloud = ""
                        sb = get_supabase_client()
                        if sb:
                            cloud = "，雲端檔案已刪除" if _sb_delete_photo(sb, _photo_key(code, suffix)) else "，雲端檔案刪除失敗或不存在"
                            try:    # 同時清掉雲端資料表裡的照片路徑，否則下次上傳會把舊路徑當成「雲端原有」保留下來
                                _col = {"外觀照片": "appearance_photo_path", "銘牌照片": "nameplate_photo_path",
                                        "銘牌照片2": "nameplate_photo_path2"}[photo_key]
                                sb.table("equipment").update({_col: None}).eq("equipment_code", code).execute()
                                cloud += "，雲端路徑已清除"
                            except Exception:
                                cloud += "，雲端路徑清除失敗（下次上傳前請再確認）"
                        log_activity("移除照片", f"{rec.get('設備名稱','')}（{rec.get('設備編號','')}）{photo_key}{cloud}")
                        st.session_state[rot_key] = 0
                        st.session_state.pop(flag, None)
                        _rerun_detail()
                with c_no:
                    if st.button("取消", key=f"rm_no_{tag}_{loop_idx}_{db_idx}", use_container_width=True):
                        st.session_state.pop(flag, None)
                        _rerun_detail()

        def _save_rotated(photo_key, rot_key, d_idx):
            """從資料庫讀原圖 → 旋轉 → 壓縮 → 存回"""
            try:
                raw_b64 = st.session_state["db"][d_idx].get(photo_key)
                if not raw_b64:
                    st.error("找不到照片資料")
                    return
                raw_bytes = base64.b64decode(raw_b64)
                img_src = Image.open(BytesIO(raw_bytes)).convert("RGB")
                angle = st.session_state[rot_key]
                img_out = img_src.rotate(-angle, expand=True)
                buf = BytesIO()
                img_out.save(buf, format="JPEG", quality=92)
                rotated_bytes = compress_photo_bytes(buf.getvalue())
                st.session_state["db"][d_idx][photo_key] = base64.b64encode(rotated_bytes).decode()
                save_json(st.session_state["db"])
                st.session_state[rot_key] = 0
                st.success(f"✅ {photo_key}已儲存！")
                _rerun_detail()
            except Exception as e:
                st.error(f"儲存失敗：{e}")

        # 第 2 張銘牌照片是「選填」：只有本來就有資料，或目前在修改模式下
        # （方便隨時補傳）才會多顯示第 3 欄，平常瀏覽不會佔版面。
        photo2b_data = r.get("銘牌照片2") or (
            st.session_state["db"][db_idx].get("銘牌照片2") if db_idx is not None else None)
        show_2nd_nameplate = bool(photo2b_data) or st.session_state.get("edit_mode")

        if _np_only:
            ph1 = st.container()                                  # 沒有外觀照片、非修改模式 → 這格不會畫出任何東西
            _sp_l, ph2, _sp_r = st.columns([0.09, 0.82, 0.09])    # 銘牌照片約 8 成寬、置中
        elif show_2nd_nameplate:
            ph1, ph2, ph3 = st.columns([1, 2, 2])
        else:
            ph1, ph2 = st.columns([1, 2])

        with ph1:
            photo1_data = r.get("外觀照片") or (
                st.session_state["db"][db_idx].get("外觀照片") if db_idx is not None else None)
            if photo1_data or _is_admin:
                st.caption("📷 外觀照片（直立）")
            if photo1_data:
                try:
                    st.image(_photo_display_bytes(photo1_data, st.session_state[rot_key1]),
                             use_container_width=True)
                except Exception as e:
                    st.warning(f"顯示失敗：{e}")
                if st.session_state.get("edit_mode"):
                    rc1a, rc1b = st.columns(2)
                    with rc1a:
                        if st.button("↺ 逆時針", key=f"ccw1_{loop_idx}_{db_idx}", use_container_width=True):
                            st.session_state[rot_key1] = (st.session_state[rot_key1] - 90) % 360
                            _rerun_detail()
                    with rc1b:
                        if st.button("↻ 順時針", key=f"cw1_{loop_idx}_{db_idx}", use_container_width=True):
                            st.session_state[rot_key1] = (st.session_state[rot_key1] + 90) % 360
                            _rerun_detail()
                    if st.session_state[rot_key1] != 0 and db_idx is not None:
                        if st.button("💾 儲存旋轉", key=f"sav1_{loop_idx}_{db_idx}", use_container_width=True):
                            _save_rotated("外觀照片", rot_key1, db_idx)
                    _remove_photo_ui("外觀照片", "appearance", "p1", rot_key1)
            elif _is_admin:
                st.markdown("""
<div style='background:#f1f5f9;border:2px dashed #cbd5e1;border-radius:10px;
            padding:40px 20px;text-align:center;color:#94a3b8;min-height:200px;
            display:flex;flex-direction:column;justify-content:center'>
  <div style='font-size:36px'>📷</div>
  <div style='margin-top:8px;font-size:13px'>尚未上傳外觀照片</div>
</div>""", unsafe_allow_html=True)

        with ph2:
            photo2_data = r.get("銘牌照片") or (
                st.session_state["db"][db_idx].get("銘牌照片") if db_idx is not None else None)
            if _np_only:     # 置中版面：說明文字跟著照片置中（樣式比照 st.caption）
                st.markdown("<div style='text-align:center;font-size:14px;color:rgba(49,51,63,0.6)'>🏷️ 銘牌照片（橫式）</div>",
                            unsafe_allow_html=True)
            elif photo2_data or _is_admin:
                st.caption("🏷️ 銘牌照片（橫式）")
            if photo2_data:
                try:
                    st.image(_photo_display_bytes(photo2_data, st.session_state[rot_key2]),
                             use_container_width=True)
                except Exception as e:
                    st.warning(f"顯示失敗：{e}")
                if st.session_state.get("edit_mode"):
                    rc2a, rc2b = st.columns(2)
                    with rc2a:
                        if st.button("↺ 逆時針", key=f"ccw2_{loop_idx}_{db_idx}", use_container_width=True):
                            st.session_state[rot_key2] = (st.session_state[rot_key2] - 90) % 360
                            _rerun_detail()
                    with rc2b:
                        if st.button("↻ 順時針", key=f"cw2_{loop_idx}_{db_idx}", use_container_width=True):
                            st.session_state[rot_key2] = (st.session_state[rot_key2] + 90) % 360
                            _rerun_detail()
                    if st.session_state[rot_key2] != 0 and db_idx is not None:
                        if st.button("💾 儲存旋轉", key=f"sav2_{loop_idx}_{db_idx}", use_container_width=True):
                            _save_rotated("銘牌照片", rot_key2, db_idx)
                    _remove_photo_ui("銘牌照片", "nameplate", "p2", rot_key2)
            elif _is_admin:
                st.markdown("""
<div style='background:#f1f5f9;border:2px dashed #cbd5e1;border-radius:10px;
            padding:60px 20px;text-align:center;color:#94a3b8;min-height:160px;
            display:flex;flex-direction:column;justify-content:center'>
  <div style='font-size:36px'>🏷️</div>
  <div style='margin-top:8px;font-size:13px'>尚未上傳銘牌照片</div>
</div>""", unsafe_allow_html=True)

        if show_2nd_nameplate:
            with ph3:
                st.caption("🏷️ 銘牌照片2（第2個馬達名牌，橫式）")
                if photo2b_data:
                    try:
                        st.image(_photo_display_bytes(photo2b_data, st.session_state[rot_key3]),
                                 use_container_width=True)
                    except Exception as e:
                        st.warning(f"顯示失敗：{e}")
                    if st.session_state.get("edit_mode"):
                        rc3a, rc3b = st.columns(2)
                        with rc3a:
                            if st.button("↺ 逆時針", key=f"ccw3_{loop_idx}_{db_idx}", use_container_width=True):
                                st.session_state[rot_key3] = (st.session_state[rot_key3] - 90) % 360
                                _rerun_detail()
                        with rc3b:
                            if st.button("↻ 順時針", key=f"cw3_{loop_idx}_{db_idx}", use_container_width=True):
                                st.session_state[rot_key3] = (st.session_state[rot_key3] + 90) % 360
                                _rerun_detail()
                        if st.session_state[rot_key3] != 0 and db_idx is not None:
                            if st.button("💾 儲存旋轉", key=f"sav3_{loop_idx}_{db_idx}", use_container_width=True):
                                _save_rotated("銘牌照片2", rot_key3, db_idx)
                        _remove_photo_ui("銘牌照片2", "nameplate2", "p3", rot_key3)
                elif _is_admin:
                    st.markdown("""
<div style='background:#f1f5f9;border:2px dashed #cbd5e1;border-radius:10px;
            padding:60px 20px;text-align:center;color:#94a3b8;min-height:160px;
            display:flex;flex-direction:column;justify-content:center'>
  <div style='font-size:36px'>🏷️</div>
  <div style='margin-top:8px;font-size:13px'>尚未上傳第2張銘牌照片</div>
  <div style='margin-top:4px;font-size:12px'>（如有第2個馬達名牌可在下方修改表單新增）</div>
</div>""", unsafe_allow_html=True)

    # 📐 評分明細：把「評分標準說明」頁面裡的兩種計算公式，實際套用在這台設備上算給你看，
    # 不用再切到別的頁面對照公式、自己心算。
    st.markdown("**📐 評分明細**")
    sc_col1, sc_col2 = st.columns(2)
    with sc_col1:
        st.caption("重大能源使用鑑別（A 級）")
        s_kwh_score = r.get("_xl_seu_kwh_score")
        if s_kwh_score is None: s_kwh_score = score_consumption(r["_kwh"])
        s_kw_score = r.get("_xl_seu_kw_score")
        if s_kw_score is None: s_kw_score = score_power(float(r.get("消耗功率(kW)") or 0))
        crit_score  = float(r.get("自評重大性") or 3)
        df_a = pd.DataFrame({
            "鑑別因子": ["單一設備耗能量", "單一設備消耗功率", "自評重大性", "重大性評分", "重大能源設備鑑別"],
            "分數":     [s_kwh_score, s_kw_score, crit_score, r["_sc"],
                        "⭐ A 級" if r["_seu"] == "A" else "一般設備"],
        })
        centered_table(df_a, context="equip")
    with sc_col2:
        st.caption("優先改善項目鑑別（I 級）")
        # 頻率／難易度沒填（也沒有 Excel 算好的分數）時，評分是用預設 3 分算的：分數下加一行小灰字提醒
        def _dflt(v, raw_key, xl_key):
            if _mnorm(r.get(raw_key)) or _mnorm(r.get(xl_key)):
                return v
            return f"{v}<div style='font-size:0.75em;color:#94a3b8;line-height:1.3'>未填，預設</div>"
        df_i = pd.DataFrame({
            "鑑別因子": ["設備耗能估比", "設備老舊度", "設備運轉度", "能效改善頻率",
                        "改善執行難易度", "優先改善評分", "優先改善項目鑑別"],
            "分數":     [r.get("耗能估比分數"), r.get("老舊度分數"), r.get("運轉度分數"),
                        _dflt(r.get("改善頻率分數"), "能效改善頻率", "_xl_pri_freq"),
                        _dflt(r.get("改善難易度分數"), "改善執行難易度", "_xl_pri_diff"),
                        r.get("優先改善評分"),
                        "🔧 I 級" if r.get("優先改善鑑別") == "I" else "一般設備"],
        })
        centered_table(df_i, context="equip")

    if st.session_state["edit_mode"] and db_idx is not None:
        st.markdown("---")
        cur = st.session_state["db"][db_idx]
        # v3.9：功率、數量、負載率、年運轉時數移到表單上方的「耗電量計算」區，改了就即時算出年耗電量；
        # 表單（其他欄位）按「儲存變更」時一起存檔
        _ek = f"ed_{loop_idx}_{db_idx}_n{st.session_state.get('_eq_dlg_nonce', 0)}"   # 每次開視窗都是新的一組輸入框
        _calc = kwh_calc_block(cur, _ek)
        # v3.10（S2）：設備年份與 3 個自評項目移到表單外的「評分即時試算」區，改了就即時代入評分標準
        _sp = score_preview_block(cur, _ek, _calc)
        e_year, e_crit, e_freq, e_diff = _sp["year"], _sp["crit"], _sp["freq"], _sp["diff"]
        with st.form(f"ef_{loop_idx}_{db_idx}"):
            e1, e2, e3 = st.columns(3)
            with e1:
                e_name = st.text_input("設備名稱", value=str(cur.get("設備名稱","") or ""))
                e_id   = st.text_input("設備編號", value=str(cur.get("設備編號","") or ""))
            with e2:
                e_dept = st.text_input("部門",     value=str(cur.get("設備部門","") or ""))
                e_mgr  = st.text_input("設備管理者", value=str(cur.get("設備管理者","") or ""))
            with e3:
                e_type = st.text_input("型式說明", value=str(cur.get("設備型式","") or ""))
                e_contractor = st.text_input("外包商承攬商", value=str(cur.get("外包商承攬商","") or ""))
            # 這些欄位原本只會顯示在上方的唯讀資料表，卻沒有對應的輸入框可以改，
            # 導致「畫面上明明有這一列，卻怎麼改都改不動」。這裡補齊，跟上面的欄位一起存檔。
            e5, e6, _e7 = st.columns(3)
            with e5:
                e_bldg  = st.text_input("所在棟別", value=str(cur.get("所在棟別","") or ""))
            with e6:
                e_floor = st.text_input("所在樓層", value=str(cur.get("所在樓層","") or ""))
            up1 = st.file_uploader("更新外觀照片", type=["jpg","jpeg","png"], key=f"u1_{loop_idx}_{db_idx}")
            up2 = st.file_uploader("更新銘牌照片", type=["jpg","jpeg","png"], key=f"u2_{loop_idx}_{db_idx}")
            up2b = st.file_uploader("新增/更新銘牌照片2（選填，第2個馬達名牌）",
                                     type=["jpg","jpeg","png"], key=f"u2b_{loop_idx}_{db_idx}")
            # 上傳時若瀏覽器與伺服器的即時連線（WebSocket）剛好斷掉，伺服器會回 400「Invalid session_id」，
            # 畫面一直轉圈；連線幾秒內會自動接回，移除後重選即可（另以 .streamlit/config.toml 的
            # websocketPingInterval 讓連線保持不斷，減少發生次數）。
            st.caption("📶 轉圈超過 10 秒沒好，代表連線剛好斷掉：按檔名旁的 ⓧ 移除，再重新選一次照片即可。")
            sv, cp, dl = st.columns([3,2,1])
            with sv: save_ok = st.form_submit_button("💾 儲存變更", use_container_width=True)
            with cp: copy_ok = st.form_submit_button("📋 複製為新設備", use_container_width=True)
            with dl: del_ok  = st.form_submit_button("🗑️ 刪除", use_container_width=True)
            if save_ok and _calc["err"]:
                st.error(f"❌ 沒有存檔：{_calc['err']}（請修正上方「耗電量計算」的欄位）")
            elif save_ok:
                st.session_state["db"][db_idx].update({
                    "設備名稱":e_name,"設備編號":e_id,"設備部門":e_dept,
                    **kwh_calc_values(_calc),
                    "自評重大性":e_crit,"設備管理者":e_mgr,
                    "設備型式":e_type,"所在棟別":e_bldg,"所在樓層":e_floor,
                    "設備年份":e_year,"使用年數":datetime.now().year - int(e_year),
                    "外包商承攬商":e_contractor,
                    "能效改善頻率":e_freq,"改善執行難易度":e_diff,
                })
                # 手動改過數值之後，原本從 Excel 帶進來的分數就不準了（例如功率、負載率
                # 都改了，Excel 當初算好的重大性評分卻還停在舊數字）。這裡清掉 Excel 附帶
                # 的分數欄位，改回讓程式用公式重新即時計算，兩邊才不會對不起來。
                for _xl_key in ("_xl_seu_kwh_score","_xl_seu_kw_score","_xl_sc","_xl_seu",
                                "_xl_pri_share","_xl_pri_age","_xl_pri_op","_xl_pri_freq",
                                "_xl_pri_diff","_xl_pri_score","_xl_pri_tag"):
                    st.session_state["db"][db_idx].pop(_xl_key, None)
                photo_msgs = []
                if up1:
                    b64, ok, ck = compress_photo_to_b64(up1)
                    st.session_state["db"][db_idx]["外觀照片"] = b64
                    photo_msgs.append(f"外觀照片 {ok:,.0f}KB → {ck:,.0f}KB")
                if up2:
                    b64, ok, ck = compress_photo_to_b64(up2)
                    st.session_state["db"][db_idx]["銘牌照片"] = b64
                    photo_msgs.append(f"銘牌照片 {ok:,.0f}KB → {ck:,.0f}KB")
                if up2b:
                    b64, ok, ck = compress_photo_to_b64(up2b)
                    st.session_state["db"][db_idx]["銘牌照片2"] = b64
                    photo_msgs.append(f"銘牌照片2 {ok:,.0f}KB → {ck:,.0f}KB")
                save_json(st.session_state["db"])
                log_activity("編輯設備", f"{e_name}（{e_id}）" + (f"，已壓縮：{'；'.join(photo_msgs)}" if photo_msgs else ""))
                st.success("✅ 已儲存！" + ("　📷 " + "、".join(photo_msgs) if photo_msgs else ""))
                st.rerun()
            if del_ok:
                st.session_state[f"confirm_del_{loop_idx}_{db_idx}"] = True
                _rerun_detail()
            if copy_ok:
                st.session_state[f"copy_open_{loop_idx}_{db_idx}"] = True
                _rerun_detail()

        # 複製為新設備：把這台設備的資料原樣複製成新的一台，只需要填新的設備編號，照片選填。
        # 編號必須唯一（照片檔名用編號命名，重複會互相覆蓋）。
        _cp_flag = f"copy_open_{loop_idx}_{db_idx}"
        _cp_done = f"copy_done_{loop_idx}_{db_idx}"
        _cp_msg = st.session_state.pop(_cp_done, None)      # 成功訊息只顯示一次
        if _cp_msg:
            st.success(_cp_msg)
        if st.session_state.get(_cp_flag):
            _src_name = " ".join(str(cur.get("設備名稱", "")).split())
            st.markdown(f"**📋 複製「{_src_name}（{cur.get('設備編號','')}）」為新設備**")
            _cpc = kwh_calc_block(cur, f"cp_{loop_idx}_{db_idx}_n{st.session_state.get('_eq_dlg_nonce', 0)}", title="⚡ 新設備的耗電量（預設同原設備，可先調整）")
            with st.form(f"cpf_{loop_idx}_{db_idx}"):
                st.caption("其他欄位（含評分）原樣帶過去，只需要填新的設備編號；照片選填，也可以建立後再補。")
                cp_code = st.text_input("新設備編號 *", key=f"cp_code_{loop_idx}_{db_idx}")
                cp_u1 = st.file_uploader("外觀照片（選填）", type=["jpg","jpeg","png"], key=f"cp_u1_{loop_idx}_{db_idx}")
                cp_u2 = st.file_uploader("銘牌照片（選填）", type=["jpg","jpeg","png"], key=f"cp_u2_{loop_idx}_{db_idx}")
                cc_ok, cc_no = st.columns(2)
                with cc_ok: cp_create = st.form_submit_button("建立", type="primary", use_container_width=True)
                with cc_no: cp_cancel = st.form_submit_button("取消", use_container_width=True)
                if cp_cancel:
                    st.session_state.pop(_cp_flag, None)
                    _rerun_detail()
                if cp_create:
                    code_n = " ".join(str(cp_code or "").split())
                    existing = {" ".join(str(x.get("設備編號") or "").split()).lower() for x in st.session_state["db"]}
                    if not code_n:
                        st.error("請輸入新設備編號。")
                    elif _cpc["err"]:
                        st.error(f"❌ {_cpc['err']}（請修正上方「新設備的耗電量」）")
                    elif code_n.lower() in existing:
                        st.error(f"設備編號「{code_n}」已經存在，請換一個。")
                    else:
                        import copy as _copy
                        new_rec = _copy.deepcopy(st.session_state["db"][db_idx])
                        new_rec["設備編號"] = code_n
                        new_rec["外觀照片"] = new_rec["銘牌照片"] = new_rec["銘牌照片2"] = None
                        _cv = kwh_calc_values(_cpc)
                        if any(_mnorm(new_rec.get(k)) != _mnorm(v) for k, v in _cv.items()):
                            # 耗電量有調整：Excel 帶來的分數不再準確，改由程式依新數值計算
                            for _xl_key in ("_xl_seu_kwh_score", "_xl_seu_kw_score", "_xl_sc", "_xl_seu", "_xl_pri_share",
                                            "_xl_pri_age", "_xl_pri_op", "_xl_pri_freq", "_xl_pri_diff", "_xl_pri_score", "_xl_pri_tag"):
                                new_rec.pop(_xl_key, None)
                        new_rec.update(_cv)
                        cp_msgs = []
                        if cp_u1:
                            b64, ok, ck = compress_photo_to_b64(cp_u1)
                            new_rec["外觀照片"] = b64; cp_msgs.append(f"外觀照片 {ok:,.0f}KB → {ck:,.0f}KB")
                        if cp_u2:
                            b64, ok, ck = compress_photo_to_b64(cp_u2)
                            new_rec["銘牌照片"] = b64; cp_msgs.append(f"銘牌照片 {ok:,.0f}KB → {ck:,.0f}KB")
                        st.session_state["db"].append(new_rec)
                        save_json(st.session_state["db"])
                        log_activity("複製設備", f"{_src_name}（{cur.get('設備編號','')} → {code_n}）"
                                     + (f"，已壓縮：{'；'.join(cp_msgs)}" if cp_msgs else ""))
                        st.session_state[_cp_done] = (f"✅ 已建立新設備「{_src_name}（{code_n}）」"
                                                      + ("；照片：" + "、".join(cp_msgs) if cp_msgs else "；照片可之後在這台設備的編輯表單補上")
                                                      + "。關閉視窗後清單會更新。")
                        st.session_state.pop(_cp_flag, None)
                        _rerun_detail()

        if st.session_state.get(f"confirm_del_{loop_idx}_{db_idx}"):
            st.error(f"⚠️ 確定要刪除「{cur.get('設備名稱','') }」（{cur.get('設備編號','')}）嗎？此操作無法復原。")
            cc1, cc2 = st.columns(2)
            with cc1:
                if st.button("✅ 確定刪除", key=f"confirm_yes_{loop_idx}_{db_idx}", use_container_width=True, type="primary"):
                    log_activity("刪除設備", f"{cur.get('設備名稱','')}（{cur.get('設備編號','')}）")
                    st.session_state["db"].pop(db_idx)
                    save_json(st.session_state["db"])
                    del st.session_state[f"confirm_del_{loop_idx}_{db_idx}"]
                    st.warning("已刪除。")
                    st.rerun()
            with cc2:
                if st.button("取消", key=f"confirm_no_{loop_idx}_{db_idx}", use_container_width=True):
                    del st.session_state[f"confirm_del_{loop_idx}_{db_idx}"]
                    _rerun_detail()


# v3.10（S2）：儀表板每個圖表放進一張有邊框的卡片，卡片頂端是淺灰標題列；所有區塊標題統一 16px 粗體深藍。
# 標題大小固定 16px，不跟「版面格式設定」的儀表板標題大小（雲端存的是舊預設 28px，會讓全部標題變很大）。
DASH_CARD_CSS = """<style>
.dash-card-h { font-size:16px; font-weight:700; color:#1a3a5c; background:#f8fafc; border-bottom:1px solid #eef2f6;
  margin:-1rem -1rem 0.6rem -1rem; padding:10px 16px; border-radius:0.5rem 0.5rem 0 0; }
div[data-testid="stExpander"] summary p { font-size:16px !important; font-weight:700; color:#1a3a5c; }
</style>"""

def _dash_card(title):
    """回傳一個有邊框的容器（卡片），頂端放標題列；用法：with _dash_card("每月用電 (kWh)"): ..."""
    c = st.container(border=True)
    c.markdown(f"<div class='dash-card-h'>{_html.escape(title)}</div>", unsafe_allow_html=True)
    return c

def _rows_for_year(rows, year):
    """v3.10：依設備啟用年份（設備年份）篩選：只納入「設備年份 ≤ year」的設備。
    沒填或填錯設備年份的設備視為很早就有，每一年都計入（使用者選 a），回傳 (篩選後清單, 未填年份台數)。
    每台設備的功率、時數、評分仍用目前的數值，只篩選要不要算進去。"""
    out, miss = [], 0
    for r in rows:
        try:
            yv = int(float(r.get("設備年份")))
        except (TypeError, ValueError):
            yv = None
        if yv is None or yv <= 0:
            miss += 1
            out.append(r)
        elif yv <= year:
            out.append(r)
    return out, miss

def _dash_year_view(pp, years, rows):
    """v3.10：儀表板上半部（依年份切換）。資料來自 plant_power（評估表表8 匯入）：
    年份切換 → 主要指標卡片（全廠總用電＋較前一年同期、EUI、覆蓋率、已盤查設備）→ 每月用電（依廠區堆疊＋前一年同月虛線）
    → 各廠區占比（環形圖）＋歷年用電總覽（點長條也能切換年份）。年度未滿 12 個月時：總用電與 EUI 為累計值，
    較前一年用同期月份比較，覆蓋率不計算。顏色固定跟著廠區（不隨排序變動），三色為色弱可辨識的組合。
    設備台數、A 級台數、覆蓋率改用「依啟用年份篩選後」的設備（_rows_for_year）。
    回傳 (選取年份, 篩選後設備清單, 未填設備年份台數)，供下方各系統統計使用。"""
    _PC = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#6a4ce2"]
    Y = years
    floor = pp.get("floor_area") or FLOOR_AREA
    def _plants(y):
        return list((pp["years"][y].get("plants") or {}).keys())
    all_plants = []
    for y in Y:
        for p_ in _plants(y):
            if p_ not in all_plants:
                all_plants.append(p_)
    pcol = {p_: _PC[i % len(_PC)] for i, p_ in enumerate(all_plants)}
    def _tot(y):
        pl = pp["years"][y]["plants"]
        return [sum(v[i] for v in pl.values()) for i in range(12)]
    def _mos(y):
        return int(pp["years"][y].get("months") or 12)
    def _yoy(y):
        i = Y.index(y)
        if i == 0 or str(int(y) - 1) not in Y:
            return None
        py, m = str(int(y) - 1), _mos(y)
        pv = sum(_tot(py)[:m])
        return ((sum(_tot(y)[:m]) - pv) / pv * 100 if pv else None), py, m
    _lbl = lambda y: f"{y}（1–{_mos(y)}月）" if _mos(y) < 12 else y

    # 「歷年用電總覽」點長條 → 切換年份：要在年份選單建立之前改它的值（Streamlit 不允許建立後再改）
    _ev = st.session_state.get("dash_yr_chart")
    try:
        _pts = (_ev or {}).get("selection", {}).get("points", [])
    except Exception:
        _pts = []
    if _pts:
        _sel = str(_pts[0].get("customdata", [None])[0] if isinstance(_pts[0].get("customdata"), list) else _pts[0].get("customdata") or "")
        if _sel in Y and st.session_state.get("_dash_yr_seen") != _sel:
            st.session_state["dash_year"] = _sel
        st.session_state["_dash_yr_seen"] = _sel
    if st.session_state.get("dash_year") not in Y:
        st.session_state["dash_year"] = Y[-1]

    # v3.10（C1＋T1）：只留標題與數字，不放補充說明（資料來源、累計註記、計算說明都拿掉）
    # v3.10（G1）：年份切換鈕緊接在標題右邊並放大；選中的年份為深藍底白字。
    # CSS 只套用在 key＝dash_hdr 這個容器裡的分段按鈕，不影響其他頁面的按鈕（依 Streamlit 的 aria-checked 屬性判斷選中）
    st.markdown("""<style>
    .st-key-dash_hdr [data-testid="stButtonGroup"] button { min-height:40px; padding:6px 20px; }
    .st-key-dash_hdr [data-testid="stMarkdownContainer"] { margin-bottom:0 !important; }
    .st-key-dash_hdr [data-testid="stElementContainer"] { margin-bottom:0 !important; }
    .st-key-dash_hdr [data-testid="stButtonGroup"] button p { font-size:16px !important; }
    .st-key-dash_hdr [data-testid="stButtonGroup"] button[aria-checked="true"] {
        background:#1a3a5c !important; border-color:#1a3a5c !important; }
    .st-key-dash_hdr [data-testid="stButtonGroup"] button[aria-checked="true"] p { color:#ffffff !important; font-weight:600; }
    </style>""", unsafe_allow_html=True)
    with st.container(horizontal=True, vertical_alignment="center", gap="medium", key="dash_hdr"):
        st.markdown("<div style='font-size:20px;font-weight:700;color:#1a3a5c;white-space:nowrap'>全廠能耗儀表板</div>",
                    unsafe_allow_html=True, width="content")
        y = st.segmented_control("年份", Y, key="dash_year", label_visibility="collapsed") or Y[-1]

    t = sum(_tot(y)); m = _mos(y); o = _yoy(y)
    rows, _nmiss = _rows_for_year(rows, int(y))          # 只算當年（含）以前啟用的設備
    inv_kwh = sum(r["_kwh"] for r in rows)
    n_a = sum(1 for r in rows if r["_seu"] == "A")
    # 四張卡片同高；內容靠上對齊，四張卡片的標題與數字在同一條水平線上
    _card = ("border:1px solid #e8edf3;border-radius:12px;padding:16px 16px 12px;background:#fff;min-height:104px;"
             "box-sizing:border-box;display:flex;flex-direction:column;justify-content:flex-start")
    _lb = "font-size:13px;color:#64748b;margin-bottom:2px"
    _v = "font-size:26px;font-weight:700;color:#1a3a5c;line-height:1.2"
    c1, c2, c3, c4 = st.columns(4)
    c1.markdown(f"<div style='{_card}'><div style='{_lb}'>{y} 年全廠總用電 (kWh)</div>"
                f"<div style='{_v}'>{t:,.0f}</div></div>", unsafe_allow_html=True)
    c2.markdown(f"<div style='{_card}'><div style='{_lb}'>EUI (度/㎡·年)</div>"
                f"<div style='{_v}'>{t / floor:,.1f}</div></div>", unsafe_allow_html=True)
    c3.markdown(f"<div style='{_card}'><div style='{_lb}'>盤查耗電覆蓋率</div>"
                f"<div style='{_v}'>{'—' if m < 12 else f'{inv_kwh / t * 100:.1f}%'}</div></div>", unsafe_allow_html=True)
    c4.markdown(f"<div style='{_card}'><div style='{_lb}'>已盤查設備 (台)</div>"
                f"<div style='{_v}'>{len(rows)}</div>"
                f"<div style='font-size:13px;color:#BA7517;font-weight:600'>A 級 {n_a} 台</div></div>", unsafe_allow_html=True)
    st.markdown("<div style='height:6px'></div>", unsafe_allow_html=True)

    # 每月用電：依廠區堆疊，前一年同月全廠用電畫成灰色虛線（同一個 kWh 軸）
    MO = [f"{i + 1}月" for i in range(12)]
    pl = pp["years"][y]["plants"]
    fig = go.Figure()
    for p_ in _plants(y):
        fig.add_bar(x=MO, y=[v if v else None for v in pl[p_]], name=p_, marker_color=pcol[p_],
                    marker_line=dict(color="#ffffff", width=1.5),
                    hovertemplate=f"{p_}：%{{y:,.0f}} kWh<extra></extra>")
    if o:
        fig.add_scatter(x=MO, y=_tot(o[1]), name=f"{o[1]} 年全廠", mode="lines+markers",
                        line=dict(color="#9ca3af", width=2, dash="dash"), marker=dict(size=6),
                        hovertemplate=f"{o[1]} 年全廠：%{{y:,.0f}} kWh<extra></extra>")
    fig.update_layout(barmode="stack", height=340, margin=dict(t=10, b=10, l=10, r=10), hovermode="x unified",
                      plot_bgcolor="white", paper_bgcolor="white", bargap=0.35,
                      legend=dict(orientation="h", yanchor="top", y=-0.08, xanchor="center", x=0.5, traceorder="normal"),
                      yaxis=dict(tickformat=",", gridcolor="#eef2f6"), xaxis=dict(showgrid=False))
    with _dash_card("每月用電 (kWh)"):
        st.plotly_chart(fig, use_container_width=True, key="dash_month_chart")

    d1, d2 = st.columns(2)
    with d1, _dash_card("各廠區用電占比"):
        _pv = [sum(pl[p_]) for p_ in _plants(y)]
        fp = go.Figure(go.Pie(labels=_plants(y), values=_pv, hole=0.62, sort=False,
                              marker=dict(colors=[pcol[p_] for p_ in _plants(y)], line=dict(color="#ffffff", width=2)),
                              textinfo="percent", hovertemplate="<b>%{label}</b><br>%{value:,.0f} kWh<br>%{percent}<extra></extra>"))
        fp.update_layout(height=320, margin=dict(t=10, b=10, l=10, r=10),
                         annotations=[dict(text=f"全廠<br><b>{t:,.0f}</b>", showarrow=False, font=dict(size=14, color="#1a3a5c"))],
                         legend=dict(orientation="h", yanchor="top", y=-0.02, xanchor="center", x=0.5))
        st.plotly_chart(fp, use_container_width=True, key="dash_plant_pie")
    with d2, _dash_card("歷年用電總覽"):          # 點長條仍可切換年份
        _yt = [sum(_tot(x)) for x in Y]
        fy = go.Figure(go.Bar(x=[_lbl(x) for x in Y], y=_yt, customdata=Y,
                              marker_color=["#1a3a5c" if x == y else "#cbd5e1" for x in Y],
                              text=[f"{v:,.0f}" for v in _yt], textposition="outside", width=0.5,
                              hovertemplate="%{x}<br>全廠 %{y:,.0f} kWh<extra></extra>"))
        fy.update_layout(height=320, margin=dict(t=20, b=10, l=10, r=10),
                         plot_bgcolor="white", paper_bgcolor="white", clickmode="event+select",
                         yaxis=dict(tickformat=",", gridcolor="#eef2f6", range=[0, max(_yt) * 1.15]),
                         xaxis=dict(showgrid=False, type="category"))   # 年份當分類，不要被當成數字座標
        st.plotly_chart(fy, use_container_width=True, key="dash_yr_chart", on_select="rerun", selection_mode="points")
    return y, rows, _nmiss

if "儀表板" in menu:
    st.markdown(DASH_CARD_CSS, unsafe_allow_html=True)
    rows = all_calc()

    if len(rows) == 0:
        st.warning("⚠️ 資料庫是空的，請前往「🔄 從Excel重新載入」重新載入資料。")
        st.stop()

    tot_kwh = sum(r["_kwh"] for r in rows)
    tot_a   = sum(1 for r in rows if r["_seu"] == "A")
    cov     = round(tot_kwh / TOTAL_KWH * 100, 1) if TOTAL_KWH else 0
    eui     = round(TOTAL_KWH / FLOOR_AREA, 2)

    _pp = st.session_state.get("plant_power") or {}
    _pp_years = sorted((_pp.get("years") or {}).keys())
    if _pp_years:
        # v3.10：選年份後，下面各系統統計（圖表、摘要表、A 級清單）都改用依啟用年份篩選後的設備
        _dy, rows, _nmiss = _dash_year_view(_pp, _pp_years, rows)
        tot_kwh = sum(r["_kwh"] for r in rows)
        tot_a   = sum(1 for r in rows if r["_seu"] == "A")
    else:
        # 還沒匯入年度用電（能源基線資料管理頁）：維持原本的 6 張 KPI 卡片
        # KPI 卡片 第一列
        k1, k2, k3 = st.columns(3)
        for col, val, lbl, color in [
            (k1, f"{TOTAL_KWH:,}", "全廠年實際總用電 (kWh)", "#1a3a5c"),
            (k2, str(eui),          "EUI 能源強度 (度/㎡·年)", "#2563a8"),
            (k3, str(len(rows)),    "已盤查設備總數（台）",    "#00c896"),
        ]:
            _fs = st.session_state.get("fmt",{}).get("dash_title_size", 28)
            _ff = st.session_state.get("fmt",{}).get("font_family","Noto Sans TC")
            col.markdown(
                f'<div class="kpi" style="text-align:center;font-family:{_ff}">' +
                f'<div class="kpi-v" style="color:{color};font-size:{_fs}px">{val}</div>' +
                f'<div class="kpi-l" style="font-size:{max(10,int(_fs*0.4))}px">{lbl}</div></div>',
                unsafe_allow_html=True
            )
        st.markdown("<div style='margin:8px 0'></div>", unsafe_allow_html=True)
        # KPI 卡片 第二列
        k4, k5, k6 = st.columns(3)
        for col, val, lbl, color in [
            (k4, str(tot_a),  "A 級重大耗能設備（台）", "#f59e0b"),
            (k5, f"{cov}%",   "盤查耗電覆蓋率（估算）", "#8b5cf6"),
            (k6, f"{FLOOR_AREA:,.0f} ㎡", "廠區樓地板面積",    "#64748b"),
        ]:
            _fs = st.session_state.get("fmt",{}).get("dash_title_size", 28)
            _ff = st.session_state.get("fmt",{}).get("font_family","Noto Sans TC")
            col.markdown(
                f'<div class="kpi" style="text-align:center;font-family:{_ff}">' +
                f'<div class="kpi-v" style="color:{color};font-size:{_fs}px">{val}</div>' +
                f'<div class="kpi-l" style="font-size:{max(10,int(_fs*0.4))}px">{lbl}</div></div>',
                unsafe_allow_html=True
            )
    st.markdown("<br>", unsafe_allow_html=True)

    # 系統彙總
    sys_agg = {}
    for r in rows:
        s = r.get("系統別", "其他")
        sys_agg.setdefault(s, {"kwh": 0, "a": 0, "n": 0})
        sys_agg[s]["kwh"] += r["_kwh"]
        sys_agg[s]["a"]   += 1 if r["_seu"] == "A" else 0
        sys_agg[s]["n"]   += 1

    df_sys = pd.DataFrame([
        {
            "系統別":       s,
            "耗電量(kWh/年)": round(v["kwh"], 0),
            "佔比(%)":      round(v["kwh"] / tot_kwh * 100, 1) if tot_kwh > 0 else 0,
            "設備數":       v["n"],
            "A級設備":      v["a"],
        }
        for s, v in sys_agg.items()
        if v["kwh"] > 0   # ← 只顯示有耗電量的系統
    ])

    # v3.10：年度模式下各系統統計依設備啟用年份篩選（設備年份 ≤ 選取年份；未填年份的設備每年都計入）
    # v3.10（C1）：兩張圖都依耗電量由大到小排列，顏色依 SYSTEM_COLORS 對應系統（未列出的系統用深灰）
    if len(df_sys) > 0:
        df_sys = df_sys.sort_values("耗電量(kWh/年)", ascending=False).reset_index(drop=True)
    _sys_col = lambda n: SYSTEM_COLORS.get(n, "#5f6b7a")
    ch1, ch2 = st.columns([1, 1])
    with ch1, _dash_card("各系統用電占比"):
        if len(df_sys) > 0:
            fig_pie = px.pie(
                df_sys,
                values="耗電量(kWh/年)",
                names="系統別",
                hole=0.40,
                color="系統別",
                color_discrete_map={n: _sys_col(n) for n in df_sys["系統別"]},
            )
            _ptot = float(df_sys["耗電量(kWh/年)"].sum()) or 1.0
            fig_pie.update_traces(
                # v3.10：占比小於 3% 的區塊太窄，不在圖上印百分比（滑鼠移上去仍看得到），避免擠成直排的小字
                texttemplate=["%{percent}" if v / _ptot >= 0.03 else "" for v in df_sys["耗電量(kWh/年)"]],
                textposition="inside",
                insidetextorientation="horizontal",
                # v3.10：圓環只用上方 86% 的高度，下方留給圖例，圖例不會再蓋住圓環底部
                domain=dict(x=[0, 1], y=[0.14, 1]),
                textfont=dict(size=st.session_state.get('fmt',{}).get('dash_chart_font_size', 13)),
                hovertemplate="<b>%{label}</b><br>%{value:,.0f} kWh<br>%{percent}<extra></extra>",
                sort=False,                                     # 照 df_sys 的順序（已由大到小），不讓 Plotly 另外排序
                marker=dict(line=dict(color="#ffffff", width=2)),
                # 黃、粉紅、灰色底上用黑字，其他用白字，百分比才看得清楚
                insidetextfont=dict(color=["#0b0b0b" if _sys_col(n) in ("#f2a600", "#ee7fac", "#a3a3a3") else "#ffffff"
                                           for n in df_sys["系統別"]]),
            )
            fig_pie.update_layout(
                legend=dict(
                    orientation="h",
                    yanchor="bottom", y=0,
                    xanchor="center", x=0.5,
                    bgcolor="rgba(0,0,0,0)",
                    font=dict(size=st.session_state.get('fmt',{}).get('dash_chart_font_size', 13))
                ),
                margin=dict(t=10, b=10, l=20, r=20),
                height=380,
            )
            st.plotly_chart(fig_pie, use_container_width=True)
        else:
            st.info("無耗電量資料，無法顯示圓餅圖。")

    with ch2, _dash_card("各系統年耗電量 (kWh)"):
        if len(df_sys) > 0:
            _dcf = st.session_state.get('fmt',{}).get('dash_chart_font_size', 13)
            fig_bar = go.Figure(go.Bar(
                x=df_sys["系統別"],
                y=df_sys["耗電量(kWh/年)"],
                text=df_sys["耗電量(kWh/年)"].apply(lambda v: f"{v:,.0f}"),
                textposition="outside",
                textfont=dict(size=_dcf),
                marker_color=[_sys_col(n) for n in df_sys["系統別"]],
                width=0.5,
            ))
            fig_bar.update_layout(
                height=380,
                margin=dict(t=30, b=60, l=60, r=20),
                plot_bgcolor="white", paper_bgcolor="white",
                yaxis_tickformat=",",
                xaxis=dict(tickfont=dict(size=_dcf)),
                yaxis=dict(tickfont=dict(size=_dcf)),
                bargap=0.3,
            )
            st.plotly_chart(fig_bar, use_container_width=True)

    # v3.10（D2）：各系統耗能摘要與 A 級設備清單收進預設收合的「明細表」展開區，平常畫面只留圖表；
    # 內容與欄位不變（年度模式下同樣是依設備啟用年份篩選後的設備）
    a_rows = sorted([r for r in rows if r["_seu"] == "A"],
                    key=lambda r: r["_kwh"], reverse=True)
    with st.expander("明細表（各系統耗能摘要、A 級重大耗能設備）", expanded=False):
        st.markdown("**各系統耗能摘要**")
        if len(df_sys) > 0:
            df_show = df_sys.copy()
            df_show["耗電量(kWh/年)"] = df_show["耗電量(kWh/年)"].apply(lambda v: f"{v:,.0f}")
            df_show["佔比(%)"]        = df_show["佔比(%)"].apply(lambda v: f"{v:.1f}%")
            centered_table(df_show, context="dash")
        if a_rows:
            st.markdown("**A 級重大耗能設備（依耗電量排序）**")
            # v3.10（P2）：新增「占 XXXX 年全廠用電」欄（百分比＋小長條）與表尾「A 級合計」列。
            # 分母＝儀表板上方所選年份的全廠總用電（表8 匯入，與「XXXX 年全廠總用電」卡片同一個數字）；
            # 還沒匯入年度用電時沿用原本的全廠年總用電 TOTAL_KWH；該年沒有用電資料就顯示「—」。
            if _pp_years:
                _a_den = sum(sum(v) for v in ((_pp["years"].get(_dy) or {}).get("plants") or {}).values())
                _a_lbl = f"占{_dy}年全廠用電"
                _a_cap = f"{_dy} 年全廠總用電"
            else:
                _a_den, _a_lbl, _a_cap = TOTAL_KWH, "占全廠年用電", "全廠年總用電"
            _a_max = max((r["_kwh"] for r in a_rows), default=0) or 1
            def _a_share(v, bar=True, sysn=""):
                if not _a_den:
                    return "—"
                _t = f"{v / _a_den * 100:.2f}%"
                if not bar:
                    return f"<b>{_t}</b>"
                return (f"<div style='display:flex;align-items:center;gap:8px;justify-content:center'>"
                        f"<span style='min-width:52px;text-align:right'>{_t}</span>"
                        f"<span style='display:inline-block;width:70px;height:8px;border-radius:4px;background:#eef0f4'>"
                        f"<span style='display:block;width:{v / _a_max * 70:.0f}px;height:8px;border-radius:4px;"
                        f"background:{SYSTEM_COLORS.get(sysn, '#5f6b7a')}'></span></span></div>")   # 長條顏色＝該系統在圖表上的顏色
            if _a_den:
                st.caption(f"占比分母：{_a_cap} {_a_den:,.0f} kWh")
            _a_df = pd.DataFrame([{
                "系統":         r.get("系統別", ""),
                "設備名稱":     r.get("設備名稱", ""),
                "編號":         r.get("設備編號", ""),
                "部門":         r.get("設備部門", ""),
                "功率(kW)":    r.get("消耗功率(kW)", ""),
                "年耗電(kWh)": f"{r['_kwh']:,.0f}",
                _a_lbl:        _a_share(r["_kwh"], sysn=r.get("系統別", "")),
                "重大性評分":  r["_sc"],
                "管理者":       r.get("設備管理者", ""),
            } for r in a_rows])
            _a_sum = sum(r["_kwh"] for r in a_rows)
            _a_df.loc[len(_a_df)] = ["", "", "", "", f"<b>A 級合計（{len(a_rows)} 台）</b>",
                                     f"<b>{_a_sum:,.0f}</b>", _a_share(_a_sum, bar=False), "", ""]
            centered_table(_a_df, context="dash", max_height=460)

    # ── 各項能源耗能占比（v3.10：改成「占比」「數據」兩張卡片，標題與上方一致）

    # 能源數據：沒匯入年度資料時用原本寫死的數字；有匯入時依選取年份讀「表5 各項能源耗能占比」（kWh），
    # 該年沒有表5（例如年度進行中）就顯示「尚無能源使用數據」，不拿別年的數字充數（使用者選 a）
    _en_raw = None
    if _pp_years:
        _en_raw = (_pp.get("energy") or {}).get(_dy)
    else:
        _en_raw = {"汽油": 9339.49023, "柴油": 20090.1181, "外購電力": 1911641}
    if _en_raw:
        TOTAL_ENERGY_KWH = sum(_en_raw.values())
        ENERGY_DATA = {k: {"kwh_per_m2": v, "pct": v / TOTAL_ENERGY_KWH * 100} for k, v in _en_raw.items()}
        _top = max(ENERGY_DATA, key=lambda k: ENERGY_DATA[k]["kwh_per_m2"])
    _ECOL = {"汽油": "#3b82f6", "柴油": "#ef4444", "外購電力": "#22c55e"}   # 顏色固定跟著能源種類

    e_col1, e_col2 = st.columns([1, 1])
    with e_col1, _dash_card("各項能源耗能占比"):
        if not _en_raw:
            st.info(f"{_dy} 年尚無能源使用數據")
        else:
            fig_energy = go.Figure(go.Pie(
                labels=list(ENERGY_DATA.keys()),
                values=[v["pct"] for v in ENERGY_DATA.values()],
                hole=0.40, sort=False,
                marker_colors=[_ECOL.get(k, "#94a3b8") for k in ENERGY_DATA],
                textinfo="percent",
                textposition="inside",
                insidetextorientation="radial",
                textfont=dict(size=st.session_state.get('fmt',{}).get('dash_chart_font_size', 13)),
                hovertemplate="<b>%{label}</b><br>占比：%{value:.2f}%<extra></extra>",
            ))
            fig_energy.update_layout(
                legend=dict(
                    orientation="h",
                    yanchor="top", y=-0.05,
                    xanchor="center", x=0.5,
                    font=dict(size=st.session_state.get('fmt',{}).get('dash_chart_font_size', 13))
                ),
                margin=dict(t=10, b=60, l=20, r=20),
                height=380,
            )
            st.plotly_chart(fig_energy, use_container_width=True)

    with e_col2, _dash_card("各項能源耗能數據"):
        if not _en_raw:
            st.info(f"{_dy} 年尚無能源使用數據")
        else:
            df_energy_show = pd.DataFrame([{"能源來源": k, "能耗評估(kWh/公秉)": f"{v['kwh_per_m2']:,.2f}",
                                            "耗能占比(%)": f"{v['pct']:.2f}%"} for k, v in ENERGY_DATA.items()])
            centered_table(df_energy_show, context="dash")
            _dhsz = st.session_state.get("fmt", {}).get("dash_title_size", 28)
            _dhlsz = max(10, int(_dhsz * 0.4))
            st.markdown(f"""
            <div style='background:#f0fdf4;border-left:4px solid #22c55e;
                        padding:14px 16px;border-radius:6px;margin-top:12px'>
              <div style='font-size:{_dhlsz}px;color:#64748b;margin-bottom:4px'>全廠實際總耗能量</div>
              <div style='font-size:{_dhsz}px;font-weight:800;color:#166534'>
                {TOTAL_ENERGY_KWH:,.3f} <span style='font-size:{_dhlsz}px;font-weight:400'>kWh/公秉</span>
              </div>
              <div style='font-size:{_dhlsz}px;color:#64748b;margin-top:8px'>
                {_top}占全廠能源 <strong style='color:#166534'>{ENERGY_DATA[_top]["pct"]:.2f}%</strong>，
                為最主要能源來源
              </div>
            </div>
            """, unsafe_allow_html=True)

# ─────────────────────────────────────────────────────────────────────────────
# ── 頁面二：設備盤查與照片管理
# ─────────────────────────────────────────────────────────────────────────────
elif "設備盤查" in menu:

    # 「標題」設定同時控制：展開卡標題文字、摘要卡片數字、設備明細的 4 個數字方塊（st.metric）。
    # Streamlit 沒有提供官方參數可以直接調整 st.expander() 或 st.metric() 的字體大小，
    # 這裡用 CSS 選擇 data-testid（比內部 class 名稱穩定，不會因為 Streamlit 版本更新就失效）
    # 局部覆蓋，只在這個頁面生效。
    _etsz = st.session_state.get("fmt", {}).get("equip_title_size", 14)
    st.markdown(f"""
    <style>
    div[data-testid="stExpander"] summary p {{ font-size: {_etsz}px; }}
    div[data-testid="stMetricValue"] {{ font-size: {_etsz}px; }}
    </style>
    """, unsafe_allow_html=True)

    # 新增設備表單（修改模式）
    if st.session_state["edit_mode"]:
        with st.expander("➕ 新增設備（展開填寫）", expanded=False):
            # v3.9：功率、數量、負載率、年運轉時數在表單上方的「耗電量計算」區，改了就即時算出年耗電量
            _addc = kwh_calc_block({"消耗功率(kW)": 5.0, "設備數量": 1, "負載率": 0.85, "運轉時數(hr/年)": 2000.0},
                                   f"add_{st.session_state.get('add_calc_ver', 0)}")
            with st.form("add_form", clear_on_submit=True):
                c1, c2, c3 = st.columns(3)
                with c1:
                    in_sys  = st.selectbox("所屬系統", list(SYSTEM_SHEETS.keys()))
                    in_name = st.text_input("設備名稱 *")
                    in_id   = st.text_input("設備編號 *")
                with c2:
                    in_type = st.text_input("型式/說明")
                    in_dept = st.text_input("設備部門")
                    in_bldg = st.text_input("所在棟別")
                with c3:
                    in_yr   = st.number_input("設備年份", 1990, 2030, 2015)
                    in_crit = st.slider("自評重大性 (1~5)", 1, 5, 3)
                c4, c5 = st.columns(2)
                with c4:
                    in_freq = st.slider("能效改善頻率（1=5年內新機，5=10年以上從未改善）", 1, 5, 3)
                with c5:
                    in_diff = st.slider("改善執行難易度（1=不會改善，5=可立即改善）", 1, 5, 3)
                pic1 = st.file_uploader("📷 設備外觀照片", type=["jpg","jpeg","png"])
                pic2 = st.file_uploader("🏷️ 銘牌照片",     type=["jpg","jpeg","png"])
                pic2b = st.file_uploader("🏷️ 銘牌照片2（選填，若有第2個馬達名牌）", type=["jpg","jpeg","png"])

                if st.form_submit_button("💾 提交寫入資料庫", use_container_width=True):
                    if not in_name or not in_id:
                        st.error("設備名稱與編號為必填！")
                    elif _addc["err"]:
                        st.error(f"❌ {_addc['err']}（請修正上方「耗電量計算」的欄位）")
                    else:
                        photo1_b64, photo2_b64, photo2b_b64 = None, None, None
                        photo_msgs = []
                        if pic1:
                            photo1_b64, ok, ck = compress_photo_to_b64(pic1)
                            photo_msgs.append(f"外觀照片 {ok:,.0f}KB → {ck:,.0f}KB")
                        if pic2:
                            photo2_b64, ok, ck = compress_photo_to_b64(pic2)
                            photo_msgs.append(f"銘牌照片 {ok:,.0f}KB → {ck:,.0f}KB")
                        if pic2b:
                            photo2b_b64, ok, ck = compress_photo_to_b64(pic2b)
                            photo_msgs.append(f"銘牌照片2 {ok:,.0f}KB → {ck:,.0f}KB")
                        new = {
                            "系統別": in_sys, "設備名稱": in_name, "設備編號": in_id,
                            "設備型式": in_type, "設備部門": in_dept, "所在棟別": in_bldg,
                            **kwh_calc_values(_addc), "設備年份": in_yr,
                            "使用年數": datetime.now().year - int(in_yr),
                            "自評重大性": in_crit,
                            "能效改善頻率": in_freq, "改善執行難易度": in_diff,
                            "外觀照片": photo1_b64,
                            "銘牌照片": photo2_b64,
                            "銘牌照片2": photo2b_b64,
                        }
                        st.session_state["db"].append(new)
                        save_json(st.session_state["db"])
                        log_activity("新增設備", f"{in_name}（{in_id}）" + (f"，已壓縮：{'；'.join(photo_msgs)}" if photo_msgs else ""))
                        st.session_state["add_calc_ver"] = st.session_state.get("add_calc_ver", 0) + 1   # 耗電量計算區回到預設值
                        st.success(f"✅ 設備【{in_name}】已寫入！" + ("　📷 " + "、".join(photo_msgs) if photo_msgs else ""))
                        st.rerun()

    # ── 搜尋 + 設備篩選 + 照片狀態篩選：三格直排、共用一個確認鍵（v3.6）
    # 改好條件後按一次「套用搜尋與篩選」才一起套用；在搜尋框按 Enter（或改完點到框外）也會一起套用。
    # 搜尋框清空時自動套用空白，避免「框看起來是空的、實際還在用舊關鍵字篩選」。
    # 設備篩選：全部／A 級重大設備／五個系統。選系統＝切到該系統（系統模式與卡片連動；搜尋模式只列該系統）。
    # 點卡片時若下拉目前是某個系統，下拉要跟著換成被點的系統：下拉選單已經建立之後不能再改它的值，
    # 所以點卡片時先留一個旗標，下一次執行時、在建立下拉選單之前套用。
    _SEU_OPTIONS = ["全部", "A 級重大設備"] + list(SYSTEM_SHEETS)
    _PHOTO_OPTIONS = ["全部", "缺外觀照片", "缺銘牌照片", "外觀與銘牌皆缺", "照片齊全"]
    _sync_to = st.session_state.pop("_seu_f_sync", None)
    if _sync_to in _SEU_OPTIONS:
        st.session_state["seu_f_val"] = _sync_to
        st.session_state["seu_f_draft"] = _sync_to
    if st.session_state.get("seu_f_val") not in _SEU_OPTIONS:      # 舊的選項值（例如已拿掉的「一般設備」）→ 視為「全部」
        st.session_state["seu_f_val"] = "全部"
        st.session_state.pop("seu_f_draft", None)
    st.session_state.setdefault("kw_f_val", "")
    st.session_state.setdefault("photo_f_val", "全部")
    if st.session_state["photo_f_val"] not in _PHOTO_OPTIONS:
        st.session_state["photo_f_val"] = "全部"

    def _apply_filters():
        """把三格目前的內容（草稿）一起套用"""
        ss = st.session_state
        ss["kw_f_val"] = ss.get("kw_f_draft", ss["kw_f_val"])
        ss["seu_f_val"] = ss.get("seu_f_draft", ss["seu_f_val"])

    _fcol, _fsp = st.columns([1, 2])
    with _fcol:
        _kw_draft = st.text_input(
            "🔍 搜尋設備名稱 / 編號 / 部門 / 型號說明 / 所在棟別 / 所在樓層（跨系統搜尋）",
            value=st.session_state["kw_f_val"], key="kw_f_draft", on_change=_apply_filters,
            help="可用空格分隔多個關鍵字，每個都出現才會列出（例如「烘箱 謙銳」「二廠 烘箱」）。棟別與樓層可以連著打（二廠1F）、用空格隔開（二廠 1F），「1樓」等於「1F」。"
                 "全形半形、大小寫、空白與符號（- _ / . 等）都不影響，「DV452」可以找到「DV-452」。")
        st.selectbox("設備篩選", _SEU_OPTIONS, index=_SEU_OPTIONS.index(st.session_state["seu_f_val"]), key="seu_f_draft")
        # 照片缺漏相關功能（篩選、統計、清單、下載）只在管理員解鎖（修改模式）時顯示；
        # 唯讀模式固定視為「全部」，_photo_match 會直接放行，不影響原本的清單。
        # v3.10（F2）：「照片狀態篩選」下拉選單改成下方 4 張可點的數字卡片（點一下立即篩選，再點一次取消）
        if st.button("🔍 套用搜尋與篩選", key="filters_confirm", type="primary", use_container_width=True):
            _apply_filters()
            st.rerun()
    if _kw_draft == "" and st.session_state["kw_f_val"] != "":
        st.session_state["kw_f_val"] = ""
        st.rerun()
    kw_f  = st.session_state["kw_f_val"]
    seu_f = st.session_state["seu_f_val"]
    photo_f = st.session_state["photo_f_val"] if st.session_state["edit_mode"] else "全部"
    # v3.10（D1）：資料缺漏卡片的篩選（None＝不篩）；和照片卡片互斥，一次只套用一張卡片；只在修改模式生效
    _DATA_OPTIONS = ("缺功率", "缺運轉時數", "缺設備年份", "缺部門", "無正式編號", "編號重複")
    if st.session_state.get("data_f_val") not in _DATA_OPTIONS:
        st.session_state["data_f_val"] = None
    data_f = st.session_state["data_f_val"] if st.session_state["edit_mode"] else None
    rows  = all_calc()

    # v3.10（D1）：資料缺漏判斷（全部設備共用同一套規則）
    def _blank_num(v):
        try:
            return float(v) == 0
        except (TypeError, ValueError):
            return not str(v or "").strip()
    _id_norm = lambda r: " ".join(str(r.get("設備編號", "") or "").split()).upper()
    _id_cnt = {}
    for _r in rows:
        _k = _id_norm(_r)
        if _k and not _k.startswith("NOID_"):
            _id_cnt[_k] = _id_cnt.get(_k, 0) + 1
    _DATA_RULES = {
        "缺功率":     lambda r: _blank_num(r.get("消耗功率(kW)")),
        "缺運轉時數": lambda r: _blank_num(r.get("運轉時數(hr/年)")),
        "缺設備年份": lambda r: _blank_num(r.get("設備年份")),
        "缺部門":     lambda r: not str(r.get("設備部門", "") or "").strip(),
        "無正式編號": lambda r: (not _id_norm(r)) or _id_norm(r).startswith("NOID_"),
        # 只看編號：去掉頭尾空白、英文統一大寫後出現 2 次以上，每一台都列出（NOID_ 不算）
        "編號重複":   lambda r: _id_cnt.get(_id_norm(r), 0) > 1,
    }

    # 照片缺漏統計（不受上面篩選影響，永遠統計全部設備）＋缺漏清單＋可下載 CSV（僅修改模式）
    if st.session_state["edit_mode"]:
        n_no_app  = sum(1 for r in rows if not r.get("外觀照片"))
        n_no_name = sum(1 for r in rows if not r.get("銘牌照片"))
        n_no_both = sum(1 for r in rows if not r.get("外觀照片") and not r.get("銘牌照片"))
        n_full = sum(1 for r in rows if r.get("外觀照片") and r.get("銘牌照片"))
        # v3.10（F2）：照片缺漏統計改成 4 張可點的數字卡片。點一下＝只列出該類設備（立即套用，不用按「套用」）；
        # 再點一次同一張＝取消（回到全部）。選中的卡片為深藍框淺藍底。統計數字永遠算全部設備，不受篩選影響。
        st.markdown(f"<div style='font-size:13px;color:#64748b;margin:4px 0'>📷 照片缺漏（全部 {len(rows)} 台）"
                    f"{'　｜　目前篩選：' + st.session_state['photo_f_val'].replace('外觀與銘牌皆缺', '兩者皆缺') + '（再點一次取消）' if st.session_state['photo_f_val'] != '全部' else ''}</div>",
                    unsafe_allow_html=True)
        st.markdown("""<style>
        .st-key-photo_cards div[data-testid="stButton"] button { min-height:72px; border-radius:10px; border:1px solid #e2e8f0;
            background:#fff; justify-content:flex-start; padding:8px 14px; }
        .st-key-photo_cards div[data-testid="stButton"] button:hover { border-color:#378ADD; }
        .st-key-photo_cards div[data-testid="stButton"] button p { text-align:left; font-size:13px; color:#64748b; line-height:1.35; }
        .st-key-photo_cards div[data-testid="stButton"] button p strong { font-size:24px; color:#1a3a5c; font-weight:700; }
        .st-key-photo_cards div[data-testid="stButton"] button[kind="primary"] { border:2px solid #1a3a5c; background:#E6F1FB; }
        </style>""", unsafe_allow_html=True)
        with st.container(key="photo_cards"):
            _pcs = st.columns(4)
            for _pc, (_pv, _pt, _pn) in zip(_pcs, [("缺外觀照片", "缺外觀照片", n_no_app), ("缺銘牌照片", "缺銘牌照片", n_no_name),
                                                   ("外觀與銘牌皆缺", "兩者皆缺", n_no_both), ("照片齊全", "照片齊全", n_full)]):
                _on = st.session_state["photo_f_val"] == _pv
                if _pc.button(f"{_pt}  \n**{_pn}**", key=f"photo_card_{_pv}", type="primary" if _on else "secondary",
                              use_container_width=True):
                    st.session_state["photo_f_val"] = "全部" if _on else _pv
                    st.session_state["data_f_val"] = None        # D1：和資料卡片互斥
                    st.rerun()

        # v3.10（D1）：資料缺漏 6 張卡片，操作方式與照片卡片相同（點一下篩選、再點一次取消），兩排互斥。
        # 數字永遠統計全部設備；「編號重複」數字用紅色。只讀資料，不改任何欄位。
        _dn = {k: sum(1 for r in rows if f(r)) for k, f in _DATA_RULES.items()}
        st.markdown(f"<div style='font-size:13px;color:#64748b;margin:10px 0 4px'>🧾 資料缺漏（全部 {len(rows)} 台）"
                    f"{'　｜　目前篩選：' + st.session_state['data_f_val'] + '（再點一次取消）' if st.session_state['data_f_val'] else ''}</div>",
                    unsafe_allow_html=True)
        st.markdown("""<style>
        .st-key-data_cards div[data-testid="stButton"] button { min-height:72px; border-radius:10px; border:1px solid #e2e8f0;
            background:#fff; justify-content:flex-start; padding:8px 12px; }
        .st-key-data_cards div[data-testid="stButton"] button:hover { border-color:#378ADD; }
        .st-key-data_cards div[data-testid="stButton"] button p { text-align:left; font-size:13px; color:#64748b; line-height:1.35; }
        .st-key-data_cards div[data-testid="stButton"] button p strong { font-size:24px; color:#1a3a5c; font-weight:700; }
        .st-key-data_cards div[data-testid="stButton"] button[kind="primary"] { border:2px solid #1a3a5c; background:#E6F1FB; }
        .st-key-data_card_dup div[data-testid="stButton"] button p strong { color:#c0392b; }
        </style>""", unsafe_allow_html=True)
        _dkeys = {"缺功率": "kw", "缺運轉時數": "hr", "缺設備年份": "yr", "缺部門": "dept", "無正式編號": "noid", "編號重複": "dup"}
        with st.container(key="data_cards"):
            _dcs = st.columns(6)
            for _dc, _dv in zip(_dcs, _DATA_OPTIONS):
                _on = st.session_state["data_f_val"] == _dv
                with _dc.container(key=f"data_card_{_dkeys[_dv]}"):
                    if st.button(f"{_dv}  \n**{_dn[_dv]}**", key=f"data_btn_{_dkeys[_dv]}",
                                 type="primary" if _on else "secondary", use_container_width=True):
                        st.session_state["data_f_val"] = None if _on else _dv
                        st.session_state["photo_f_val"] = "全部"   # 和照片卡片互斥
                        st.rerun()
        _missing = [{
            "系統別": r.get("系統別",""), "設備名稱": r.get("設備名稱",""), "設備編號": r.get("設備編號",""),
            "設備部門": r.get("設備部門",""), "所在棟別": r.get("所在棟別",""),
            "缺外觀照片": "是" if not r.get("外觀照片") else "",
            "缺銘牌照片": "是" if not r.get("銘牌照片") else "",
        } for r in rows if not r.get("外觀照片") or not r.get("銘牌照片")]
        if _missing:
            _df_missing = pd.DataFrame(_missing)
            with st.expander(f"📋 缺照片設備清單（{len(_missing)} 台）", expanded=False):
                st.dataframe(_df_missing, use_container_width=True, hide_index=True, height=320)
            st.download_button("⬇️ 下載缺照片設備清單（CSV）",
                               _df_missing.to_csv(index=False).encode("utf-8-sig"),
                               file_name="缺照片設備清單.csv", mime="text/csv", key="dl_missing_photos")

    def _photo_match(r):
        a, n = bool(r.get("外觀照片")), bool(r.get("銘牌照片"))
        if photo_f == "缺外觀照片":     return not a
        if photo_f == "缺銘牌照片":     return not n
        if photo_f == "外觀與銘牌皆缺": return (not a) and (not n)
        if photo_f == "照片齊全":       return a and n
        if data_f:                      return _DATA_RULES[data_f](r)   # v3.10（D1）：資料缺漏卡片
        return True

    # 建立一次性的索引表（O(1) 查找）。原本 get_db_idx() 每叫一次就把整個資料庫
    # （335 筆）掃過一遍，335 台設備等於做了超過 10 萬次比對，是頁面很慢的主因之一。
    db_index = {}
    for i, d in enumerate(st.session_state["db"]):
        key = (str(d.get("系統別","")), str(d.get("設備名稱","")), str(d.get("設備編號","")))
        db_index[key] = i

    def get_db_idx(r):
        key = (str(r.get("系統別","")), str(r.get("設備名稱","")), str(r.get("設備編號","")))
        return db_index.get(key)

    PAGE_SIZE = 20  # 每頁最多顯示幾台設備，避免一次把上百個展開卡片（含照片）全部畫出來

    # @st.fragment：點設備名稱時，只重跑「清單＋詳情視窗」這一小塊，不用把整頁
    # （側邊欄、篩選列、摘要卡片、全部設備重新計分…）整個重跑一遍，點選反應會快很多。
    # 若部署後發現清單或視窗行為怪怪的，把下面這一行 @st.fragment 刪掉就會退回整頁重跑。
    @st.fragment
    def _equipment_table_view(items, start, key_prefix, show_system=False, max_kwh=None, show_rank=False):
        """設備清單：每台設備一排，「設備名稱」本身是按鈕，點了彈出詳情視窗。
        字體大小與對齊（置中／靠左）受「版面格式設定」的設備盤查表格字體、表格對齊控制（名稱按鈕撐滿整格，文字依對齊設定置中或靠左）；
        評分 4.0 以上顯示紅色圓角標籤。照片有無欄位只在管理員解鎖後顯示。
        代價：沒有「點標題排序」，清單順序固定（系統模式為 A 級在前、再依年耗電由大到小）。
        v3.10（H 方案的精簡表格）：名稱改成連結樣式（不再是方框按鈕），A 級改成名稱前的「⭐」；
        棟別＋樓層合併成「位置」；年耗電旁加長條（以 max_kwh 為滿格，跨頁比例一致）。"""
        import html as _html
        if not items:
            st.info("沒有符合條件的設備。")
            return
        _fmt = st.session_state.get("fmt", {})
        fs = _fmt.get("equip_table_size", st.session_state.get("font_size", 14))
        align = "center" if _fmt.get("equip_table_align", "center") == "center" else "left"
        flex = "center" if align == "center" else "flex-start"
        is_admin = st.session_state["edit_mode"]

        cols = []
        if show_rank:                       # v3.10（Q1）：搜尋結果依耗電排序時，最前面顯示名次
            cols.append(("#", 0.45))
        if show_system:
            cols.append(("系統", 1.1))
        cols += [("設備名稱", 2.3), ("編號", 1.2), ("部門", 1.2), ("位置", 1.8),
                 ("年耗電(kWh)", 1.8), ("評分", 0.8)]
        if is_admin:
            cols += [("外觀照片", 1.0), ("銘牌照片", 1.0)]
        widths = [w for _, w in cols]
        _maxk = max_kwh or max((r["_kwh"] for r in items), default=0) or 1

        # v3.7：畫面變窄時等比例縮小（字體與內距跟著清單寬度縮放，排版不變）。
        # 以清單寬度 _EQ_REF_W px 為基準：寬度 ≥ 基準時用版面設定的字體大小（最大值），變窄時按比例縮小，
        # 最小 _EQ_MIN_FS px，避免小到看不見；欄位也不再因 Streamlit 的手機版規則改成上下排列。
        _EQ_REF_W, _EQ_MIN_FS = 1500, 10
        _k = fs / _EQ_REF_W
        _fz = f"clamp({min(_EQ_MIN_FS, fs)}px, calc(100cqw * {_k:.6f}), {fs}px)"
        _pv = "clamp(2px, calc(100cqw * 0.0053), 8px)"      # 上下內距：基準寬度時 8px
        _ph = "clamp(3px, calc(100cqw * 0.0067), 10px)"     # 左右內距：基準寬度時 10px
        st.markdown(f"""
        <style>
        .st-key-eq_tbl {{ container-type: inline-size; }}
        .st-key-eq_tbl [data-testid="stHorizontalBlock"] {{ gap:0 !important; border-bottom:1px solid #e2e8f0;
            flex-wrap:nowrap !important; }}
        .st-key-eq_tbl [data-testid="stColumn"] {{ padding:0 !important; min-width:0 !important; }}
        .st-key-eq_tbl .eqc {{ font-size:{_fz}; text-align:{align}; padding:{_pv} {_ph}; color:#1e293b; overflow-wrap:anywhere; }}
        .st-key-eq_tbl .eqh {{ background:#1a3a5c; color:#fff; font-weight:700; padding:{_pv} {_ph}; }}
        .st-key-eq_tbl div[data-testid="stButton"] {{ width:100%; padding:calc({_pv} / 2) {_ph}; }}
        .st-key-eq_tbl div[data-testid="stButton"] button {{
            border:none; border-radius:4px; background:transparent; min-height:0; padding:calc({_pv} / 2.5) {_ph};
            width:100% !important; justify-content:{flex}; box-shadow:none; }}
        .st-key-eq_tbl div[data-testid="stButton"] button [data-testid="stMarkdownContainer"] {{ width:100%; text-align:{align}; }}
        .st-key-eq_tbl div[data-testid="stButton"] button p {{ font-size:{_fz} !important; color:#0C447C !important;
            text-align:{align}; width:100%; }}
        .st-key-eq_tbl div[data-testid="stButton"] button:hover {{ background:#eff6ff; }}
        .st-key-eq_tbl div[data-testid="stButton"] button:hover p {{ text-decoration:underline; }}
        .st-key-eq_tbl .eqloc {{ display:inline-block; padding:0 8px; border-radius:6px; background:#f1efe8; color:#444441; }}
        .st-key-eq_tbl .eqkw {{ display:flex; align-items:center; gap:0.5em; text-align:left; }}
        .st-key-eq_tbl .eqkw .eqbw {{ flex:1 1 auto; min-width:0; line-height:0; }}
        .st-key-eq_tbl .eqkw .eqnum {{ flex:0 0 auto; min-width:4.2em; text-align:right; font-variant-numeric:tabular-nums; }}
        .st-key-eq_tbl .eqbar {{ display:inline-block; height:0.6em; border-radius:4px; background:#85b7eb;
            vertical-align:middle; margin-right:6px; }}
        .st-key-eq_tbl .eqkw .eqbar {{ margin-right:0; max-width:100%; }}
        .st-key-eq_tbl .eqsc {{ display:inline-block; min-width:2.6em; border-radius:10px; padding:0 8px;
            background:#f1efe8; color:#444441; text-align:center; }}
        </style>
        """, unsafe_allow_html=True)

        clicked = None
        with st.container(key="eq_tbl"):
            head = st.columns(widths, vertical_alignment="center")
            for ci, (title, _) in enumerate(cols):
                head[ci].markdown(f"<div class='eqc eqh'>{title}</div>", unsafe_allow_html=True)
            for li, r in enumerate(items):
                row = st.columns(widths, vertical_alignment="center")
                # 資料裡有些名稱前面帶空白（例如「 抽真空攪拌機」），顯示前去掉頭尾空白
                name = " ".join(str(r.get("設備名稱", "") or "").split())
                for ci, (title, _) in enumerate(cols):
                    with row[ci]:
                        if title == "設備名稱":
                            _lbl = ("⭐ " if r["_seu"] == "A" else "") + (name or "（未命名）")
                            if st.button(_lbl, key=f"eqbtn_{key_prefix}_{start + li}", use_container_width=True):
                                clicked = (r, start + li)
                            continue
                        if title == "#":
                            txt = f"<span style='color:#94a3b8'>{start + li + 1}</span>"
                        elif title == "系統":
                            txt = _html.escape(" ".join(str(r.get("系統別", "") or "").split()))
                        elif title == "編號":
                            txt = _html.escape(" ".join(str(r.get("設備編號", "") or "").split()))
                        elif title == "部門":
                            txt = _html.escape(" ".join(str(r.get("設備部門", "") or "").split()))
                        elif title == "位置":
                            _loc = " ".join(f"{r.get('所在棟別', '') or ''} {r.get('所在樓層', '') or ''}".split())
                            txt = f"<span class='eqloc'>{_html.escape(_loc)}</span>" if _loc else ""
                        elif title == "年耗電(kWh)":
                            # K2：數字在前（固定寬度、靠右、等寬數字，千分位上下對齊），長條接在後面從固定起點畫
                            # （長度＝佔滿格比例）；不受「版面格式設定」的表格對齊方式影響
                            _w = max(0.0, min(1.0, r["_kwh"] / _maxk)) * 100
                            txt = (f"<div class='eqkw'><span class='eqnum'>{r['_kwh']:,.0f}</span>"
                                   f"<span class='eqbw'><span class='eqbar' style='width:{_w:.1f}%'></span></span></div>")
                        elif title == "評分":
                            txt = (f"<span class='eqsc' style='background:#E24B4A;color:#fff;font-weight:600'>{r['_sc']:.1f}</span>"
                                   if r["_sc"] >= 4.0 else f"<span class='eqsc'>{r['_sc']:.1f}</span>")
                        elif title == "外觀照片":
                            txt = "✓" if r.get("外觀照片") else "✗"
                        else:
                            txt = "✓" if r.get("銘牌照片") else "✗"
                        st.markdown(f"<div class='eqc'>{txt}</div>", unsafe_allow_html=True)

        if clicked:
            r0, idx0 = clicked
            # v3.10 修正：每次「點設備名稱打開視窗」都換一個新編號，視窗內耗電量計算／評分試算的輸入框
            # 會用全新的 key，一定從資料重新帶入初值，不會沿用 Streamlit 留下的舊狀態（曾出現輸入框空白、
            # 年份 1980、滑桿 1 分）。視窗內的操作只重跑視窗本身，不會經過這裡，所以打到一半的內容不受影響。
            st.session_state["_eq_dlg_nonce"] = st.session_state.get("_eq_dlg_nonce", 0) + 1

            @st.dialog(f"📋 {' '.join(str(r0.get('設備名稱','') or '').split())}（{' '.join(str(r0.get('設備編號','') or '').split())}）", width="large", on_dismiss="rerun")
            def _detail_dialog():
                # 視窗內的操作只會重跑視窗本身，所以每次都從資料庫抓最新的一份，
                # 避免旋轉照片後還顯示開窗當下的舊照片。
                d_idx = get_db_idx(r0)
                r_live = dict(r0)
                if d_idx is not None:
                    r_live.update(st.session_state["db"][d_idx])
                _render_equipment_detail(r_live, d_idx, idx0)
            _detail_dialog()
        else:
            st.caption("👆 點設備名稱，會彈出該設備的詳情與照片視窗")

    if kw_f:
        # ── 搜尋模式
        # 比對欄位：設備名稱、設備編號、設備部門、型號說明（設備型式）、所在棟別、所在樓層（棟別緊接著樓層，所以可以連著打「二廠1F」）。
        # 比對規則：先把全形轉半形、轉小寫，再拿掉所有空白與符號（- _ / . ° 等，只留文字與數字），
        # 所以「DV452」「dv-452」「ＤＶ－４５２」都找得到「DV-452」，換行也不影響。
        # 關鍵字可用空格分成多個，每一個都要出現（AND）。
        import unicodedata
        # 「1樓」視同「1F」（數字加樓才轉換，「頂樓」這類不受影響），所以「二廠 1樓」「二廠1F」都找得到二廠 1F 的設備
        _norm = lambda t: re.sub(r"[\W_]+", "", re.sub(r"(\d+)\s*樓", r"\1F", unicodedata.normalize("NFKC", str(t or ""))).lower())
        _terms = [n for n in (_norm(w) for w in unicodedata.normalize("NFKC", kw_f).split()) if n]
        def _kw_match(r):
            hay = _norm(f"{r.get('設備名稱','')} {r.get('設備編號','')} {r.get('設備部門','')} {r.get('設備型式','')} {r.get('所在棟別','')} {r.get('所在樓層','')}")
            return all(t in hay for t in _terms)
        filtered = [r for r in rows
                    if (seu_f=="全部" or (seu_f=="A 級重大設備" and r["_seu"]=="A") or (seu_f in SYSTEM_SHEETS and r.get("系統別")==seu_f))
                    and _photo_match(r)
                    and _kw_match(r)]
        # v3.10（Q1）：搜尋結果一律依年耗電由高到低排序；100 筆以內一次全部列出（不分頁），
        # 超過 100 筆（例如搜尋「課」）才改回每頁 20 筆，避免頁面拉得太長。名次與長條比例都以整份結果為準。
        filtered.sort(key=lambda r: r["_kwh"], reverse=True)
        _SEARCH_ALL_MAX = 100
        _sum_kwh = sum(r["_kwh"] for r in filtered)
        _show_all = len(filtered) <= _SEARCH_ALL_MAX
        st.caption(f"🔍 搜尋結果：**{len(filtered)}** 筆"
                   + ("（全部列出，" if _show_all else "（") + f"依年耗電由高到低）　｜　合計 **{_sum_kwh:,.0f}** kWh")
        _smax = filtered[0]["_kwh"] if filtered else None
        if _show_all:
            _equipment_table_view(filtered, 0, "search_all", show_system=True, max_kwh=_smax, show_rank=True)
        else:
            total_pages = max(1, math.ceil(len(filtered) / PAGE_SIZE))
            page = narrow_page_with_confirm("頁數", total_pages, "search_page_val", "search_page")
            start = (page - 1) * PAGE_SIZE
            _equipment_table_view(filtered[start:start + PAGE_SIZE], start, f"search_{page}", show_system=True,
                                  max_kwh=_smax, show_rank=True)
            st.caption(f"第 {page} / {total_pages} 頁")
    else:
        # ── 系統分頁模式
        # 固定先建立全部 5 個系統的卡片位置（即使篩選後某系統 0 筆也保留），
        # 避免「設備篩選」切換時卡片數量忽多忽少、版面跟著跳動。
        # 卡片只受「A 級重大設備」影響；下拉選某個系統時，五張卡片仍都保留，只是選中的卡片換成該系統。
        sys_rows = {s: [] for s in SYSTEM_SHEETS}
        for r in rows:
            if seu_f=="A 級重大設備" and r["_seu"]!="A": continue
            if not _photo_match(r): continue
            s = r.get("系統別","其他")
            sys_rows.setdefault(s,[]).append(r)

        # 摘要卡片：直接點卡片切換系統，取代原本卡片下方另外一排的 radio 選單。
        # 原理：st.button 的外觀用 CSS 改造成卡片樣式（圓角、陰影、頂部色條），
        # 目前選中的系統用 type="primary" 讓 Streamlit 原生畫出高亮外框做區分。
        # 效能考量與原本 radio 版本相同：只有被選到的那個系統才會真的被計算與渲染，
        # 其餘系統的設備明細完全不會執行，避免 335 台設備一次全部算完、全部畫出來。
        _ecsz = st.session_state.get("fmt", {}).get("equip_title_size", 14)
        if seu_f in SYSTEM_SHEETS:                                   # 下拉選了某個系統 → 以它為準
            st.session_state["equip_sys_selected"] = seu_f
        if st.session_state.get("equip_sys_selected") not in sys_rows:
            st.session_state["equip_sys_selected"] = next(iter(sys_rows))
        # v3.10（D1）：照片或資料卡片篩選中，目前這個系統卻是 0 台時，自動切到第一個有符合設備的系統，
        # 避免點了卡片只看到「沒有符合條件的設備」（例如「編號重複」全部在製程系統）
        if (photo_f != "全部" or data_f) and seu_f not in SYSTEM_SHEETS \
                and not sys_rows.get(st.session_state["equip_sys_selected"]):
            _first = next((k for k, v in sys_rows.items() if v), None)
            if _first:
                st.session_state["equip_sys_selected"] = _first

        st.markdown(f"""
        <style>
        .st-key-sys_summary_cards div[data-testid="stButton"] button {{
            height: auto; min-height: 132px; padding: 18px 10px; border-radius: 12px;
            border: 1px solid rgba(0,0,0,.06); border-top: 4px solid #2563a8;
            box-shadow: 0 1px 6px rgba(0,0,0,.10); background:#fff;
            white-space: pre-line; line-height: 1.6; font-size: {_ecsz}px;
            text-align: center; display: flex; flex-direction: column; justify-content: center;
        }}
        .st-key-sys_summary_cards div[data-testid="stButton"] button[kind="primary"] {{
            border: 2px solid #2563a8; border-top: 4px solid #2563a8; background:#eef4fb;
        }}
        .st-key-sys_summary_cards div[data-testid="stButton"] button p,
        .st-key-sys_summary_cards div[data-testid="stButton"] button[kind="primary"] p {{
            color: #000 !important;
            font-size: {_ecsz}px !important;
        }}
        </style>
        """, unsafe_allow_html=True)

        with st.container(key="sys_summary_cards"):
            card_cols = st.columns(len(sys_rows))
            for i,(sn_i,sl_i) in enumerate(sys_rows.items()):
                a_cnt = sum(1 for r in sl_i if r["_seu"]=="A")
                icon = SYSTEM_ICONS.get(sn_i,"🔧")
                label = (f"{icon} **{sn_i}**  \n"
                         f"{len(sl_i)} 台設備  \n"
                         f"A級：{a_cnt} 台  \n"
                         f"{sum(r['_kwh'] for r in sl_i):,.0f} kWh/年")
                is_sel = st.session_state["equip_sys_selected"] == sn_i
                if card_cols[i].button(label, key=f"sys_card_{sn_i}", use_container_width=True,
                                        type="primary" if is_sel else "secondary"):
                    st.session_state["equip_sys_selected"] = sn_i
                    if seu_f in SYSTEM_SHEETS:      # 下拉目前是某個系統 → 下拉跟著換成被點的系統
                        st.session_state["_seu_f_sync"] = sn_i
                    st.rerun()

        st.markdown("<br>", unsafe_allow_html=True)

        sn = st.session_state["equip_sys_selected"]
        sl = sys_rows[sn]

        a_list = [r for r in sl if r["_seu"]=="A"]
        total_kwh = sum(r['_kwh'] for r in sl)
        st.caption(f"共 **{len(sl)}** 台 ｜ A級 **{len(a_list)}** 台 ｜ 年耗電 **{total_kwh:,.0f}** kWh")

        # v3.10（H 方案）：棟別／部門快速篩選。點一下標籤就縮小範圍；標籤上的台數會依另一列目前的選擇即時更新。
        # 只篩選畫面上的清單，不影響上方摘要卡片、台數統計與下方 CSV 匯出（仍是整個系統）。
        _bkey = lambda r: " ".join(str(r.get("所在棟別", "") or "").split()) or "未填"
        _dkey = lambda r: " ".join(str(r.get("設備部門", "") or "").split()) or "未填"
        def _pick(label, key, vals_all, cnt):
            # 選項順序依「整個系統」的台數多到少，固定不動（不會因另一列的選擇而跳位置）；
            # 另一列篩選後變 0 台的選項仍保留（顯示 0）。先前選的值若已不在資料裡（例如設備被刪）就回到全部
            _all = {}
            for v in vals_all:
                _all[v] = _all.get(v, 0) + 1
            opts = ["全部"] + sorted(_all, key=lambda v: (-_all[v], v))
            if st.session_state.get(key) not in opts:
                st.session_state[key] = "全部"
            _tot = sum(cnt.values())
            v = st.pills(label, opts, selection_mode="single", key=key,
                         format_func=lambda o: f"全部 {_tot}" if o == "全部" else f"{o} {cnt.get(o, 0)}")
            return v or "全部"          # 再點一次已選的標籤會取消選取，視同「全部」
        _bsel = st.session_state.get(f"eqf_b_{sn}", "全部") or "全部"
        _dsel = st.session_state.get(f"eqf_d_{sn}", "全部") or "全部"
        _bcnt, _dcnt = {}, {}
        for r in sl:
            if _dsel == "全部" or _dkey(r) == _dsel:
                _bcnt[_bkey(r)] = _bcnt.get(_bkey(r), 0) + 1
            if _bsel == "全部" or _bkey(r) == _bsel:
                _dcnt[_dkey(r)] = _dcnt.get(_dkey(r), 0) + 1
        _fb = _pick("棟別", f"eqf_b_{sn}", [_bkey(r) for r in sl], _bcnt)
        _fd = _pick("部門", f"eqf_d_{sn}", [_dkey(r) for r in sl], _dcnt)
        fl = [r for r in sl if (_fb == "全部" or _bkey(r) == _fb) and (_fd == "全部" or _dkey(r) == _fd)]
        if _fb != "全部" or _fd != "全部":
            st.caption(f"篩選後 **{len(fl)}** 台 ｜ 年耗電 **{sum(r['_kwh'] for r in fl):,.0f}** kWh")

        # A級優先顯示在最上方，其餘設備依序排列
        sorted_sl = sorted(fl, key=lambda r: (0 if r["_seu"]=="A" else 1, -r["_kwh"]))
        _PS = PAGE_SIZE   # 每頁 20 台（與搜尋模式相同）
        _maxk = max((r["_kwh"] for r in sorted_sl), default=0)   # 長條以篩選後最大值為滿格，換頁比例不變
        _fk = f"{sn}_{_fb}_{_fd}"                                # 換篩選條件就從第 1 頁開始
        # v3.10（E1）：整張設備清單（含上下換頁）包在可收合的區塊裡，標題寫系統與台數；預設展開，
        # 收起來時只剩標題列，方便看上方卡片與篩選。展開後一樣每頁 20 台。
        _eq_lbl = f"📋 設備清單（{sn} {len(sorted_sl)} 台）"
        with st.expander(_eq_lbl, expanded=True):
            total_pages = max(1, math.ceil(len(sorted_sl) / _PS))
            page = narrow_page_with_confirm(f"{sn} 頁數", total_pages, f"page_{_fk}_val", f"page_{_fk}") if total_pages > 1 else 1
            start = (page - 1) * _PS
            if st.session_state.pop("_eq_scroll_to_tbl", False):
                # Streamlit 重跑後會停在原本的捲動位置（頁面底部），用一小段 JS 把畫面捲到清單表格開頭
                _js = ("""<script>
                (function(){var n=0;var t=setInterval(function(){
                  var el=window.parent.document.querySelector('.st-key-eq_tbl');
                  if(el){el.scrollIntoView({block:'start'});
                    /* 往回捲一點，讓上方的頁碼與表頭不被 Streamlit 頂端列遮住 */
                    var m=window.parent.document.querySelector('[data-testid="stMain"]')||window.parent.document.scrollingElement;
                    if(m){m.scrollBy(0,-160);} clearInterval(t);}
                  if(++n>40){clearInterval(t);} },100);})();
                </script>""")
                try:      # 新版 Streamlit：st.html 可直接執行 JS（window.parent 在主頁面就是自己）
                    st.html(_js, unsafe_allow_javascript=True)
                except TypeError:   # 舊版沒有這個參數時，退回 components.html（iframe 裡用 window.parent 操作主頁面）
                    import streamlit.components.v1 as _cv1
                    _cv1.html(_js, height=0)
            _equipment_table_view(sorted_sl[start:start + _PS], start, f"{_fk}_{page}", max_kwh=_maxk)
            if total_pages > 1:
                # P2：表格下方再放一組換頁按鈕（和上方共用同一個頁碼，按哪一組都可以），看完不用捲回上面
                _end = min(start + _PS, len(sorted_sl))
                narrow_page_with_confirm(f"第 {start + 1}–{_end} 台，共 {len(sorted_sl)} 台", total_pages,
                                         f"page_{_fk}_val", f"page_{_fk}_bottom", flag_key="_eq_scroll_to_tbl")  # 換頁後自動捲回表格開頭

        st.divider()
        _csv_exclude = ("外觀照片","銘牌照片","銘牌照片2","_kwh","_sc","_seu",
                        "_xl_seu_kwh_score","_xl_seu_kw_score","_xl_sc","_xl_seu",
                        "_xl_pri_share","_xl_pri_age","_xl_pri_op","_xl_pri_freq",
                        "_xl_pri_diff","_xl_pri_score","_xl_pri_tag")
        csv_data = pd.DataFrame([{k:v for k,v in r.items() if k not in _csv_exclude} for r in sl]).to_csv(index=False).encode("utf-8-sig")
        st.download_button(f"⬇️ 匯出 {sn} CSV", csv_data,
            f"SEU_{sn}_{datetime.now().strftime('%Y%m%d')}.csv","text/csv",key=f"dl_{sn}")

        # 評估表 Excel：輸出成與原始「重大能源使用設備評估表」相同的 表4-1～4-5 版面（全部系統、含公式）。
        # data 傳入函式＝按下去才產生檔案；包在 fragment 裡，下載時不會整頁重跑。
        @st.fragment
        def _assessment_xlsx_button():
            # 先把設備資料的參照存成區域變數：產生檔案的函式是在使用者按下載時才被呼叫，
            # 那時不一定還在網頁執行緒裡，不能直接讀 st.session_state。
            _db = st.session_state["db"]
            st.download_button(
                "⬇️ 匯出評估表 Excel（表4-1～4-5 格式，全部系統）",
                data=lambda: build_assessment_xlsx(_db),
                file_name=f"重大能源使用設備評估表_{datetime.now().strftime('%Y%m%d')}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key="dl_assess_xlsx",
                help="輸出成與原始評估表相同的版面與公式（不含照片），用 Excel 開啟後分數會自動計算。")
        _assessment_xlsx_button()








# ─────────────────────────────────────────────────────────────────────────────
# ── 頁面：評分標準說明
# ─────────────────────────────────────────────────────────────────────────────
elif "評分標準" in menu:
    st.subheader("📐 ISO 50001 重大能源使用設備評分標準")

    # 「標題」設定控制這個頁面裡的 #### / ##### 章節標題文字大小（Streamlit markdown
    # 標題本身沒有字體大小參數，用 CSS 覆蓋內建的 h4/h5 標籤，只在這個頁面生效）。
    _stsz = st.session_state.get("fmt", {}).get("score_title_size", 18)
    st.markdown(f"""
    <style>
    div[data-testid="stMarkdownContainer"] h4 {{ font-size: {_stsz}px; }}
    div[data-testid="stMarkdownContainer"] h5 {{ font-size: {_stsz * 0.85:.0f}px; }}
    </style>
    """, unsafe_allow_html=True)

    # ── 實例演算：拿 app 裡真實的設備，把每一步算給使用者看（數字全部即時取自系統實際計算結果，
    #    不是寫死的文字，所以設備資料或評分改了，這裡會自動跟著變）。預設用 D-069 烘箱300°C，
    #    找不到時改用目前評分最高的設備。
    def _example_equipment():
        _all = all_calc()
        _hit = [x for x in _all if str(x.get("設備編號", "")).strip() == "D-069"]
        if _hit:
            return _hit[0]
        return max(_all, key=lambda x: x["_sc"]) if _all else None

    _LBL_KWH = ["< 2,500", "2,500～5,499", "5,500～7,499", "7,500～9,999", "≥ 10,000"]
    _LBL_KW  = ["< 2.5", "2.5～4.99", "5.0～7.49", "7.5～9.99", "≥ 10"]
    _LBL_AGE = ["0～4 年", "5～9 年", "10～14 年", "15～19 年", "≥ 20 年"]
    _LBL_HRS = ["0～1,460", "1,461～2,920", "2,921～4,380", "4,381～5,840", "5,841～8,760"]

    def _lbl(labels, score):
        try:
            return labels[int(max(1, min(5, round(float(score))))) - 1]
        except Exception:
            return "—"

    def _example_card_html(equip, rows, total, passed, hit_text, miss_text):
        _fs = st.session_state.get("fmt", {}).get("score_table_size", st.session_state.get("font_size", 14))
        body = "".join(
            "<div style='display:grid;grid-template-columns:1.5fr 1.6fr .6fr .7fr;gap:6px 12px;"
            "padding:7px 0;border-bottom:1px solid #eef0f3;align-items:center'>"
            f"<span>{a}</span><span style='color:#64748b'>{b}</span><span>{c}</span><b style='font-weight:600'>{d}</b></div>"
            for a, b, c, d in rows)
        chip = (f"<span style='background:#FAEEDA;color:#633806;border-radius:10px;padding:3px 14px;font-weight:600'>{hit_text}</span>"
                if passed else
                f"<span style='background:#F1EFE8;color:#444441;border-radius:10px;padding:3px 14px;font-weight:600'>{miss_text}</span>")
        return (
            f"<div style='background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:14px 18px;"
            f"font-size:{_fs}px;color:#1e293b;margin-bottom:14px'>"
            f"<div style='font-weight:700;margin-bottom:8px;color:#1a3a5c'>範例設備：{equip.get('設備名稱','')}（{equip.get('設備編號','')}）</div>"
            "<div style='display:grid;grid-template-columns:1.5fr 1.6fr .6fr .7fr;gap:6px 12px;padding-bottom:4px;"
            "border-bottom:1px solid #cbd5e1;color:#94a3b8;font-size:0.85em'>"
            "<span>項目與實際數值</span><span>對照級距 → 分數</span><span>權重</span><span>加權後</span></div>"
            f"{body}"
            "<div style='display:flex;justify-content:space-between;align-items:center;margin-top:10px'>"
            f"<span>合計 <b style='font-weight:700'>{total}</b>（門檻 ≥ 4.0）</span>{chip}</div></div>")

    _ex = _example_equipment()
    _hl_a = None   # 範例設備在 A 級各因子落在第幾分（用來在矩陣上畫藍框）
    _hl_i = None   # 同上，I 級

    def _score_matrix_html(factors, cells, highlight=None, ex_name=""):
        """整合矩陣：列＝分數 1～5，欄＝各鑑別因子（標題帶權重），一張表看完所有級距。
        highlight 是各因子的得分，對應的格子畫藍框，標出範例設備落在哪一級。"""
        _fs = st.session_state.get("fmt", {}).get("score_table_size", st.session_state.get("font_size", 14))
        _th = ("padding:9px 12px;border:1px solid #334155;background:#1a3a5c;color:#fff;"
               "font-weight:700;text-align:center")
        head = f"<th style='{_th}'>分數</th>" + "".join(
            f"<th style='{_th}'>{n}<br><span style='font-weight:500;opacity:.8;font-size:.85em'>權重 {w}</span></th>"
            for n, w in factors)
        body = ""
        for i in range(5):
            tds = ("<td style='padding:8px 12px;border:1px solid #e2e8f0;font-weight:700;"
                   f"text-align:center;background:#f8fafc'>{i + 1}</td>")
            for j, col in enumerate(cells):
                hit = False
                if highlight is not None and highlight[j] is not None:
                    try:
                        hit = int(round(float(highlight[j]))) == i + 1
                    except Exception:
                        hit = False
                st_ = "padding:8px 12px;border:1px solid #e2e8f0;text-align:center;color:#1e293b;"
                if hit:
                    st_ += "background:#E6F1FB;box-shadow:inset 0 0 0 2px #378ADD;font-weight:600;color:#0C447C;"
                tds += f"<td style='{st_}'>{col[i]}</td>"
            body += f"<tr>{tds}</tr>"
        note = (f"<div style='margin-top:6px;font-size:.85em;color:#64748b'>藍框 ＝ 上方範例設備 {ex_name} 所在的級距</div>"
                if highlight is not None else "")
        return (f"<div style='overflow-x:auto'><table style='width:100%;border-collapse:collapse;"
                f"font-size:{_fs}px;font-family:inherit'><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>{note}")

    tab1, tab2 = st.tabs(["重大能源使用鑑別（A級）", "優先改善項目鑑別（I級）"])

    with tab1:
        if _ex:
            st.markdown("#### 📌 用實際設備算一遍")
            _s_kwh = _ex.get("_xl_seu_kwh_score")
            if _s_kwh is None: _s_kwh = score_consumption(_ex["_kwh"])
            _kw = float(_ex.get("消耗功率(kW)") or 0)
            _s_kw = _ex.get("_xl_seu_kw_score")
            if _s_kw is None: _s_kw = score_power(_kw)
            _crit = float(_ex.get("自評重大性") or 3)
            _hl_a = (_s_kwh, _s_kw, _crit)
            _rows_a = [
                (f"年耗電 {_ex['_kwh']:,.0f} kWh", f"{_lbl(_LBL_KWH, _s_kwh)} → {float(_s_kwh):g} 分", "×30%", f"{float(_s_kwh)*0.3:.2f}"),
                (f"消耗功率 {_kw:g} kW", f"{_lbl(_LBL_KW, _s_kw)} → {float(_s_kw):g} 分", "×40%", f"{float(_s_kw)*0.4:.2f}"),
                ("工廠自評重大性", f"{_crit:g} 分", "×30%", f"{_crit*0.3:.2f}"),
            ]
            st.markdown(_example_card_html(_ex, _rows_a, f"{_ex['_sc']:.1f}", _ex["_seu"] == "A",
                                           "A 級重大能源使用設備", "一般設備"), unsafe_allow_html=True)
        st.markdown("#### 評分對照矩陣（鑑別因子、權重與級距）")
        st.markdown(_score_matrix_html(
            [("年耗電量 (kWh)", "30%"), ("消耗功率 (kW)", "40%"), ("工廠自評重大性", "30%")],
            [["— ～ 2,499", "2,500 ～ 5,499", "5,500 ～ 7,499", "7,500 ～ 9,999", "10,000 以上"],
             ["— ～ 2.49", "2.5 ～ 4.99", "5.0 ～ 7.49", "7.5 ～ 9.99", "10 以上"],
             ["1（非重要管控項目）", "2", "3（需再評估）", "4", "5（既有或應該列入管控）"]],
            highlight=None, ex_name=(f"{_ex.get('設備編號','')}" if _ex else "")), unsafe_allow_html=True)
        st.caption("橫著看：找到各因子落在哪一級，就得到那一列最左邊的分數；三個因子權重合計 100%。")

        st.markdown("<br>", unsafe_allow_html=True)
        st.markdown("##### 重大能源使用鑑別級距")
        df_seu = pd.DataFrame({
            "評分範圍": ["0 ～ 1.9 分", "2 ～ 2.9 分", "3 ～ 3.9 分", "4 ～ 5.0 分"],
            "級別": ["-", "-", "-", "A"],
            "說明": ["一般設備", "一般設備", "一般設備", "重大能源使用設備（SEU）"],
        })
        centered_table(df_seu, context="score")

        st.info(
            "**計算公式：** 重大性評分 = 設備耗能估比分數 × 30% ＋ 設備功率分數 × 40% ＋ 工廠自評重大性分數 × 30%\n\n"
            "評分 ≥ 4.0 分 → 鑑別為 **A 級重大能源使用設備（SEU）**，需研提能源管理行動計畫並制訂操作規範。\n\n"
            "> 📝 備註：管控可為 SOP 或即時監控"
        )

    with tab2:
        if _ex:
            st.markdown("#### 📌 用實際設備算一遍")
            _pct = (_ex["_kwh"] / TOTAL_KWH * 100) if TOTAL_KWH else 0
            _age = float(_ex.get("使用年數") or 0)
            _hrs = float(_ex.get("運轉時數(hr/年)") or 0)
            _p_share, _p_age, _p_op = _ex.get("耗能估比分數"), _ex.get("老舊度分數"), _ex.get("運轉度分數")
            _p_freq, _p_diff = _ex.get("改善頻率分數"), _ex.get("改善難易度分數")
            _f = lambda v: float(v or 0)
            _hl_i = (_p_share, _p_age, _p_op, _p_freq, _p_diff)
            _rows_i = [
                (f"耗能佔全廠用電 {_pct:.2f}%", f"→ {_f(_p_share):g} 分", "×15%", f"{_f(_p_share)*0.15:.2f}"),
                (f"使用年數 {_age:g} 年", f"{_lbl(_LBL_AGE, _p_age)} → {_f(_p_age):g} 分", "×30%", f"{_f(_p_age)*0.30:.2f}"),
                (f"年運轉時數 {_hrs:,.0f} hr", f"{_lbl(_LBL_HRS, _p_op)} → {_f(_p_op):g} 分", "×5%", f"{_f(_p_op)*0.05:.2f}"),
                ("能效改善頻率（自評）", f"{_f(_p_freq):g} 分", "×20%", f"{_f(_p_freq)*0.20:.2f}"),
                ("改善執行難易度（自評）", f"{_f(_p_diff):g} 分", "×30%", f"{_f(_p_diff)*0.30:.2f}"),
            ]
            st.markdown(_example_card_html(_ex, _rows_i, f"{_f(_ex.get('優先改善評分')):.2f}",
                                           _ex.get("優先改善鑑別") == "I",
                                           "I 級優先改善項目", "一般設備"), unsafe_allow_html=True)
        st.markdown("#### 評分對照矩陣（鑑別因子、權重與級距）")
        st.markdown(_score_matrix_html(
            [("設備耗能佔比", "15%"), ("設備老舊度", "30%"), ("設備運轉度", "5%"),
             ("能效改善頻率", "20%"), ("改善執行難易度", "30%")],
            [["0% ～ 0.05%", "0.06% ～ 0.09%", "0.1% ～ 0.4%", "0.5% ～ 0.99%", "1% 以上"],
             ["0 ～ 4 年", "5 ～ 9 年", "10 ～ 14 年", "15 ～ 19 年", "20 年以上"],
             ["0 ～ 1,460 hr", "1,461 ～ 2,920 hr", "2,921 ～ 4,380 hr", "4,381 ～ 5,840 hr", "5,841 ～ 8,760 hr"],
             ["0 ～ 1（5年內新機）", "2", "3（10年以上能效改善1次）", "4", "5（10年以上從未改善）"],
             ["0 ～ 1（不會改善）", "2", "3（需再評估）", "4", "5（可立即改善）"]],
            highlight=None, ex_name=(f"{_ex.get('設備編號','')}" if _ex else "")), unsafe_allow_html=True)
        st.caption("橫著看：找到各因子落在哪一級，就得到那一列最左邊的分數；五個因子權重合計 100%。")

        st.markdown("<br>", unsafe_allow_html=True)
        st.markdown("##### 優先改善項目鑑別級距")
        df_pri = pd.DataFrame({
            "評分範圍": ["0 ～ 1.9 分", "2 ～ 2.9 分", "3 ～ 3.9 分", "4 ～ 5.0 分"],
            "級別": ["-", "-", "-", "I"],
            "說明": ["一般設備", "一般設備", "一般設備", "優先改善項目"],
        })
        centered_table(df_pri, context="score")

        st.info("**計算公式：** 優先改善評分 = 耗能估比分數 × 15% ＋ 老舊度分數 × 30% ＋ 運轉度分數 × 5% ＋ 改善頻率分數 × 20% ＋ 改善難易度分數 × 30%\n\n評分 ≥ 4.0 分 → 鑑別為 **I 級優先改善項目**，需優先執行能效改善作業。")


# ─────────────────────────────────────────────────────────────────────────────
# ── 頁面：能源換算與排放數據
# ─────────────────────────────────────────────────────────────────────────────
elif "能源換算" in menu:
    st.subheader("⚡ 能源換算與溫室氣體排放數據")

    # 「標題」設定同時控制：圖表標題文字、頁面裡數字方塊（st.metric）的字體大小。
    _entsz = st.session_state.get("fmt", {}).get("energy_title_size", 16)
    st.markdown(f"""
    <style>
    div[data-testid="stMetricValue"] {{ font-size: {_entsz}px; }}
    </style>
    """, unsafe_allow_html=True)

    tab1, tab2, tab3, tab4 = st.tabs([
        "熱值表", "換算表（能源使用）", "油當量表", "溫室氣體排放數據"
    ])

    # ── Tab 1：熱值表
    with tab1:
        st.markdown("#### 各能源熱值表")
        st.caption("資料來源：113年能源統計手冊－能源產品單位熱值表")
        df_heat = pd.DataFrame([
            {"能源種類": "燃料油",        "熱值": 9320,  "單位": "kcal/L"},
            {"能源種類": "車用汽油",       "熱值": 7520,  "單位": "kcal/L"},
            {"能源種類": "柴油",          "熱值": 8629,  "單位": "kcal/L"},
            {"能源種類": "液化石油氣(LPG)","熱值": 5958,  "單位": "kcal/L"},
            {"能源種類": "天然氣(NG)",    "熱值": 5925,  "單位": "kcal/m³"},
            {"能源種類": "外購電力",       "熱值": 860,   "單位": "kcal/kWh"},
            {"能源種類": "燃料煤",        "熱值": 5890,  "單位": "kcal/kg"},
        ])
        centered_table(df_heat, context="energy")

        st.markdown("#### 換算說明")
        st.info("""
- 液化石油氣：1 公斤＝1.818 公升（一般）
- 液化天然氣：1 公斤（液態）≒1.320 立方公尺（氣態）≒2.207 公升（液態）
- 丙烷混合氣：1 公斤＝1.095 立方公尺＝1.786 公升
- 1 公斤油當量 = 10,000 千卡
- 1 kWh = 3,600 kJ（千焦耳）
- 1 kcal = 4.184 kJ
- 1 kWh = 3,600 kJ = 3,600/4.184 kcal = 860.4 kcal
- 1 Mcal = 1,000 kcal = 860.4 kcal/kWh = 1.1628 kWh
        """)

    # ── Tab 2：換算表（能源使用）
    with tab2:
        st.markdown("#### 各項能源使用換算表")
        df_conv = pd.DataFrame([
            {
                "能源種類": "燃料油", "使用量": "-", "單位": "公秉",
                "用電量(kWh/公秉)": "-", "熱值(Mcal/L)": "-",
                "油當量值(kLOE/公秉)": "-", "溫室氣體排放量(公噸CO₂e/公秉)": "-"
            },
            {
                "能源種類": "汽油", "使用量": "1.0681", "單位": "公秉",
                "用電量(kWh/公秉)": "9,339.490", "熱值(Mcal/L)": "8,031.962",
                "油當量值(kLOE/公秉)": "0.80", "溫室氣體排放量(公噸CO₂e/公秉)": "2.4650"
            },
            {
                "能源種類": "柴油", "使用量": "2.0023", "單位": "公秉",
                "用電量(kWh/公秉)": "20,090.118", "熱值(Mcal/L)": "17,277.502",
                "油當量值(kLOE/公秉)": "1.73", "溫室氣體排放量(公噸CO₂e/公秉)": "6.2700"
            },
            {
                "能源種類": "液化石油氣(LPG)", "使用量": "-", "單位": "公秉",
                "用電量(kWh/公秉)": "-", "熱值(Mcal/L)": "-",
                "油當量值(kLOE/公秉)": "-", "溫室氣體排放量(公噸CO₂e/公秉)": "0.0000"
            },
            {
                "能源種類": "天然氣(NG)", "使用量": "-", "單位": "千立方公尺",
                "用電量(kWh/公秉)": "-", "熱值(Mcal/L)": "-",
                "油當量值(kLOE/公秉)": "-", "溫室氣體排放量(公噸CO₂e/公秉)": "0.0000"
            },
            {
                "能源種類": "外購電力", "使用量": "1,911.6410", "單位": "千度",
                "用電量(kWh/公秉)": "1,911,641.00", "熱值(Mcal/L)": "1,644,011.26",
                "油當量值(kLOE/公秉)": "164.40", "溫室氣體排放量(公噸CO₂e/公秉)": "906.1178"
            },
            {
                "能源種類": "燃料煤", "使用量": "-", "單位": "公噸",
                "用電量(kWh/公秉)": "-", "熱值(Mcal/L)": "-",
                "油當量值(kLOE/公秉)": "-", "溫室氣體排放量(公噸CO₂e/公秉)": "0.0000"
            },
        ])
        centered_table(df_conv, context="energy")

        # 摘要 KPI
        st.markdown("<br>", unsafe_allow_html=True)
        c1, c2, c3 = st.columns(3)
        c1.metric("外購電力用電量", "1,911,641 kWh", "千度")
        c2.metric("總油當量", "164.40 kLOE", "外購電力")
        c3.metric("總CO₂排放量", "906.12 公噸CO₂e", "外購電力貢獻")

    # ── Tab 3：油當量表
    with tab3:
        st.markdown("#### 各能源油當量換算表")
        st.caption("資料來源：113年能源統計手冊－能源產品單位熱值表")
        df_oe = pd.DataFrame([
            {"能源種類": "燃料油",         "油當量值": 0.9320, "單位": "kLOE/公秉"},
            {"能源種類": "汽油",           "油當量值": 0.7520, "單位": "kLOE/公秉"},
            {"能源種類": "柴油",           "油當量值": 0.8629, "單位": "kLOE/公秉"},
            {"能源種類": "液化石油氣(LPG)", "油當量值": 0.5958, "單位": "kLOE/公秉"},
            {"能源種類": "天然氣(NG)",     "油當量值": 0.5925, "單位": "kLOE/立方公尺"},
            {"能源種類": "外購電力",        "油當量值": 0.0860, "單位": "kLOE/千度"},
            {"能源種類": "燃料煤",         "油當量值": 0.5890, "單位": "kLOE/公噸"},
        ])
        centered_table(df_oe, context="energy")

    # ── Tab 4：溫室氣體排放數據
    with tab4:
        st.markdown("#### 溫室氣體排放數據（類別1＋類別2）")

        # 摘要卡片
        g1, g2, g3, g4 = st.columns(4)
        g1.metric("汽油排放",   "2.4650 公噸CO₂e", "類別1－移動源")
        g2.metric("柴油排放",   "6.2700 公噸CO₂e", "類別1－移動源")
        g3.metric("外購電力排放", "906.1178 公噸CO₂e", "類別2")
        g4.metric("總排放量",   "909.11 公噸CO₂e", "合計")

        st.markdown("<br>", unsafe_allow_html=True)
        st.markdown("#### 排放明細")
        df_ghg = pd.DataFrame([
            {
                "項次": 1, "設備名稱": "資車・公務車", "類別": "類別1",
                "子類別": "1.2移動燃燒直接排放", "原燃料": "汽油",
                "活動數量": 1.0681, "活動數量單位": "公秉",
                "CO₂排放量(公噸/年)": 2.3580, "GWP": 1.0,
                "排放量(公噸CO₂e/年)": 2.3580
            },
            {
                "項次": 2, "設備名稱": "資車", "類別": "類別1",
                "子類別": "1.2移動燃燒直接排放", "原燃料": "柴油",
                "活動數量": 2.0023, "活動數量單位": "公秉",
                "CO₂排放量(公噸/年)": 3.0478, "GWP": 1.0,
                "排放量(公噸CO₂e/年)": 3.0478
            },
            {
                "項次": 3, "設備名稱": "堆高機", "類別": "類別1",
                "子類別": "1.2移動燃燒直接排放", "原燃料": "柴油",
                "活動數量": 2.0023, "活動數量單位": "公秉",
                "CO₂排放量(公噸/年)": 3.1244, "GWP": 1.0,
                "排放量(公噸CO₂e/年)": 3.1244
            },
            {
                "項次": 4, "設備名稱": "未量測設定", "類別": "類別2",
                "子類別": "2.1輸入電力的間接排放", "原燃料": "外購電力",
                "活動數量": 1911.6410, "活動數量單位": "千度",
                "CO₂排放量(公噸/年)": 906.1178, "GWP": 1.0,
                "排放量(公噸CO₂e/年)": 906.1178
            },
        ])
        centered_table(df_ghg, context="energy")

        st.markdown("<br>", unsafe_allow_html=True)

        # 排放量圓餅圖
        fig_ghg = go.Figure(go.Pie(
            labels=["汽油（公務車）", "柴油（資車）", "柴油（堆高機）", "外購電力"],
            values=[2.4650, 3.0478, 3.1244, 906.1178],
            hole=0.40,
            marker_colors=["#3b82f6", "#f59e0b", "#ef4444", "#22c55e"],
            textinfo="percent",
            textposition="inside",
            insidetextorientation="radial",
            textfont=dict(size=st.session_state.get('fmt',{}).get('energy_chart_font_size', 13)),
            hovertemplate="<b>%{label}</b><br>%{value:.4f} 公噸CO₂e<br>%{percent}<extra></extra>",
        ))
        fig_ghg.update_layout(
            legend=dict(
                orientation="h",
                yanchor="top", y=-0.05,
                xanchor="center", x=0.5,
                font=dict(size=st.session_state.get('fmt',{}).get('energy_chart_font_size', 13))
            ),
            margin=dict(t=20, b=60, l=20, r=20),
            height=400,
        )
        st.plotly_chart(fig_ghg, use_container_width=True)
        st.markdown(f"<p style='text-align:center;font-size:{st.session_state.get('fmt',{}).get('energy_title_size', 16)}px;font-weight:700;color:#1a3a5c;'>溫室氣體排放來源分布</p>", unsafe_allow_html=True)

        st.info("""
**排放係數來源：**
- 溫室氣體排放係數管理表6.0.4版
- 國家溫室氣體排放係數：汽油(移動) / 柴油(固定)
- 來源：(5)國家排放係數
        """)

# ─────────────────────────────────────────────────────────────────────────────
# ── 頁面三：每日負載分析
# ─────────────────────────────────────────────────────────────────────────────
elif "負載" in menu:
    # 本頁三處文字可在修改模式編輯，存在版面格式設定（fmt，本地 layout_settings.json ＋ 雲端 layout_settings 表）；
    # 欄位清空後儲存會改回預設文字，避免出現空白標題。
    _LOAD_TXT_DEFAULTS = {
        "load_txt_title": "📈 全廠 24 小時電力負載曲線",
        "load_txt_info":  "統計區間：台電用電分析・第2類（工作日型）共 206 天",
        "load_txt_chart": "廠區 24 小時尖離峰電力負載分佈",
    }
    _fmt_l = st.session_state.setdefault("fmt", {})
    _ltxt = {k: (str(_fmt_l.get(k) or "").strip() or v) for k, v in _LOAD_TXT_DEFAULTS.items()}
    if st.session_state["edit_mode"]:
        if _lt_msg := st.session_state.pop("load_txt_flash", None):
            st.success(_lt_msg)
        with st.expander("✏️ 編輯本頁標題文字"):
            _lt_labels = {"load_txt_title": "頁面大標題", "load_txt_info": "藍色提示", "load_txt_chart": "圖表標題"}
            _lt_in = {k: st.text_input(_lt_labels[k], value=_ltxt[k], key=f"w_{k}") for k in _LOAD_TXT_DEFAULTS}
            _ltc1, _ltc2, _ = st.columns([1, 1, 3])
            if _ltc1.button("💾 儲存", key="load_txt_save", type="primary", use_container_width=True):
                for k, v in _lt_in.items():
                    v = v.strip()
                    if v and v != _LOAD_TXT_DEFAULTS[k]:
                        _fmt_l[k] = v
                    else:
                        _fmt_l.pop(k, None)
                    st.session_state.pop(f"w_{k}", None)
                save_layout(_fmt_l)
                log_activity("編輯每日負載分析頁文字", "；".join(f"{_lt_labels[k]}：{_fmt_l.get(k, '（預設）')}" for k in _lt_labels))
                st.session_state["load_txt_flash"] = "✅ 已儲存本頁標題文字"
                st.rerun()
            if _ltc2.button("↺ 恢復預設", key="load_txt_reset", use_container_width=True):
                for k in _LOAD_TXT_DEFAULTS:
                    _fmt_l.pop(k, None)
                    st.session_state.pop(f"w_{k}", None)
                save_layout(_fmt_l)
                log_activity("編輯每日負載分析頁文字", "恢復預設文字")
                st.session_state["load_txt_flash"] = "✅ 已恢復預設文字"
                st.rerun()
    st.subheader(_ltxt["load_txt_title"])
    st.info(_ltxt["load_txt_info"])

    # 「標題」設定同時控制：圖表標題文字、下方數字方塊（st.metric）的字體大小。
    _ldtsz = st.session_state.get("fmt", {}).get("load_title_size", 16)
    st.markdown(f"""
    <style>
    div[data-testid="stMetricValue"] {{ font-size: {_ldtsz}px; }}
    </style>
    """, unsafe_allow_html=True)

    # 資料來源：台電用電分析「第2類，計206天」（工作日型）。
    # 平均＝台電網頁滑鼠提示的精確值；最高／最低＝該圖灰線上緣／下緣逐小時目測（約 ±5 kW）。
    # （v3.6 前為 2024 年 6/11–10/18 尖峰期 95 天，平均以（最高＋最低）÷ 2 估算）
    df_load = pd.DataFrame({
        "時間(時)": list(range(1, 25)),
        "最高用電(kW)": [156,150,147,147,149,154,208,261,328,341,341,331,
                         295,334,373,380,374,329,267,172,163,159,157,153],
        "最低用電(kW)": [75,81,77,74,75,83,101,90,97,84,59,30,
                         21,62,89,114,137,113,96,61,59,58,55,51],
        "平均用電(kW)": [114,113,110,108,108,115,156,180,203,191,175,178,
                         156,187,213,238,258,222,181,127,121,119,115,112],
    })

    _ldcf = st.session_state.get("fmt", {}).get("load_chart_font_size", 13)
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=df_load["時間(時)"], y=df_load["最高用電(kW)"],
        name="最高", mode="lines+markers",
        line=dict(color="#ef4444", width=2)
    ))
    fig.add_trace(go.Scatter(
        x=df_load["時間(時)"], y=df_load["平均用電(kW)"],
        name="平均", mode="lines+markers",
        line=dict(color="#2563a8", width=2, dash="dash")
    ))
    fig.add_trace(go.Scatter(
        x=df_load["時間(時)"], y=df_load["最低用電(kW)"],
        name="最低", mode="lines+markers",
        line=dict(color="#22c55e", width=2),
        fill="tonexty", fillcolor="rgba(37,99,168,.06)"
    ))
    fig.update_layout(
        title=dict(text=_ltxt["load_txt_chart"],
                   font=dict(size=_ldtsz)),
        xaxis=dict(title="時間（時）", tickmode="linear", tick0=1, dtick=1,
                   tickfont=dict(size=_ldcf), title_font=dict(size=_ldcf)),
        yaxis=dict(title="電力負載 (kW)", tickfont=dict(size=_ldcf), title_font=dict(size=_ldcf)),
        legend=dict(font=dict(size=_ldcf)),
        height=420,
        plot_bgcolor="white", paper_bgcolor="white",
        hovermode="x unified"
    )
    st.plotly_chart(fig, use_container_width=True)

    # 用電最多／最少的時段以平均線判斷（代表一般工作日），下方小字另列 206 天中的單日極端值。
    # 不用「尖峰／離峰」字樣，避免和台電電價的尖峰／離峰時段混淆；灰色標籤、不顯示箭頭（delta_arrow 需 Streamlit 1.56 以上）。
    pk = df_load.loc[df_load["平均用電(kW)"].idxmax()]
    of = df_load.loc[df_load["平均用電(kW)"].idxmin()]
    xp = df_load.loc[df_load["最高用電(kW)"].idxmax()]
    xo = df_load.loc[df_load["最低用電(kW)"].idxmin()]
    pa, pb, pc = st.columns(3)
    pa.metric("⚡ 用電最多的時段", f"{int(pk['時間(時)'])}:00", f"平均需量 {int(pk['平均用電(kW)'])} kW",
              delta_color="off", delta_arrow="off")
    pa.caption(f"206 天中單日最高：{int(xp['最高用電(kW)'])} kW（{int(xp['時間(時)'])}:00）")
    pb.metric("🌙 用電最少的時段", f"{int(of['時間(時)'])}:00", f"平均需量 {int(of['平均用電(kW)'])} kW",
              delta_color="off", delta_arrow="off")
    pb.caption(f"206 天中單日最低：{int(xo['最低用電(kW)'])} kW（{int(xo['時間(時)'])}:00）")
    pc.metric("📊 日間與夜間落差", f"{int(pk['平均用電(kW)'] - of['平均用電(kW)'])} kW",
              f"約 {pk['平均用電(kW)'] / of['平均用電(kW)']:.2f} 倍", delta_color="off", delta_arrow="off")
    pc.caption(f"{int(pk['時間(時)'])}:00 平均 ÷ {int(of['時間(時)'])}:00 平均")

    st.divider()
    # 表格的時間欄顯示成「1點」「2點」…（圖表與 CSV 仍用數字）
    # v3.8：資料表改成橫向（時段在上、最高／最低／平均在下），表格內左右捲動，第一欄固定；字體與對齊沿用版面設定
    _fmtl = st.session_state.get("fmt", {})
    _lfs = _fmtl.get("load_table_size", st.session_state.get("font_size", 14))
    _lff = _fmtl.get("font_family", "Noto Sans TC")
    _lal = _fmtl.get("load_table_align", st.session_state.get("table_align", "center"))
    _num = lambda v: f"{v:,.0f}" if isinstance(v, (int, float)) and float(v).is_integer() else (f"{v:,.1f}" if isinstance(v, (int, float)) else str(v))
    _hdr = "".join(f"<th>{h}點</th>" for h in df_load["時間(時)"])
    _body = "".join(f"<tr><td class='lt-k'>{col}</td>" + "".join(f"<td>{_num(v)}</td>" for v in df_load[col]) + "</tr>"
                    for col in ("最高用電(kW)", "最低用電(kW)", "平均用電(kW)"))
    st.markdown(f"""
    <style>
    .lt-wrap {{ overflow-x:auto; border:1px solid #e2e8f0; border-radius:6px; margin-bottom:4px; }}
    .lt {{ border-collapse:collapse; font-size:{_lfs}px; font-family:'{_lff}',sans-serif; white-space:nowrap; }}
    .lt th {{ background:#1a3a5c; color:#fff; padding:8px 12px; text-align:center; font-weight:700; border:1px solid #334155; }}
    .lt td {{ padding:7px 12px; text-align:{_lal}; border:1px solid #e2e8f0; color:#1e293b; }}
    .lt tr:nth-child(even) td {{ background:#f8fafc; }}
    .lt th:first-child, .lt td.lt-k {{ position:sticky; left:0; z-index:1; }}
    .lt td.lt-k {{ background:#e2e8f0 !important; color:#1a3a5c; font-weight:700; text-align:center; }}
    </style>
    <div class="lt-wrap"><table class="lt"><thead><tr><th>時間(時)</th>{_hdr}</tr></thead><tbody>{_body}</tbody></table></div>
    <div style="font-size:0.8em;color:#94a3b8;text-align:right">↔ 左右滑動看其他時段</div>
    """, unsafe_allow_html=True)
    st.download_button(
        "⬇️ 下載負載曲線 CSV",
        df_load.to_csv(index=False).encode("utf-8-sig"),
        "YuanKuan_24H_Load.csv", "text/csv"
    )

# ─────────────────────────────────────────────────────────────────────────────
# ── 頁面：能源基線追蹤－每月單位產量耗能
# ─────────────────────────────────────────────────────────────────────────────
elif menu == "能源基線追蹤-單位產量耗能":
    st.subheader("⚡ 能源基線追蹤－每月單位產量耗能")
    st.caption("依 ISO 50001 能源基線（EnB）與能源績效指標（EnPI）追蹤生產能耗強度")
    st.markdown(f"""
    <style>
    div[data-testid="stMetricValue"] {{ font-size: {st.session_state.get("fmt", {}).get("enb_title_size", 16)}px; }}
    </style>
    """, unsafe_allow_html=True)

    MONTHS = list(range(1, 13))
    MONTH_LABELS = [f"{m}月" for m in MONTHS]
    _ey, _eyd, enb_u = _enb_page_header("unit")          # v3.8：年份選單（2026 起由原始數據計算）
    if enb_u is None:
        _enb_admin_box("unit")
        st.stop()

    # ── 修改模式：逐月填報表單 ──────────────────────────────
    if st.session_state["edit_mode"]:
        with st.expander("✏️ 編輯每月用電量／產量／基線設定", expanded=False):
            with st.form(f"enb_unit_form_{_ey}"):
                cols = st.columns(4)
                new_kwh, new_prod, new_std, new_up, new_low, new_note = [], [], [], [], [], []
                for i, m in enumerate(MONTHS):
                    with cols[i % 4]:
                        st.markdown(f"**{m} 月**")
                        new_kwh.append(st.number_input(
                            "用電量(kWh)", min_value=0.0,
                            value=float(enb_u["kwh"][i] or 0), key=f"eu_kwh_{_ey}_{m}"))
                        new_prod.append(st.number_input(
                            "產量(噸)", min_value=0.0,
                            value=float(enb_u["production"][i] or 0), key=f"eu_prod_{_ey}_{m}"))
                        new_std.append(st.number_input(
                            "能源標準基線(kWh/噸)", min_value=0.0,
                            value=float(enb_u["std"][i] or 0), key=f"eu_std_{_ey}_{m}"))
                        new_up.append(st.number_input(
                            "基線調整上限(kWh/噸)", min_value=0.0,
                            value=float(enb_u["adj_upper"][i] or 0), key=f"eu_up_{_ey}_{m}"))
                        new_low.append(st.number_input(
                            "基線調整下限(kWh/噸)", min_value=0.0,
                            value=float(enb_u["adj_lower"][i] or 0), key=f"eu_low_{_ey}_{m}"))
                        new_note.append(st.text_input(
                            "備註", value=enb_u["note"][i], key=f"eu_note_{_ey}_{m}"))
                        st.divider()
                if st.form_submit_button("💾 儲存單位產量耗能設定", use_container_width=True):
                    enb_u["kwh"], enb_u["production"] = new_kwh, new_prod
                    enb_u["std"], enb_u["adj_upper"], enb_u["adj_lower"] = new_std, new_up, new_low
                    enb_u["note"] = new_note
                    _enb_mark_edited(_ey, "monthly_unit")
                    save_enb(st.session_state["enb"])
                    st.success("✅ 已儲存！")
                    st.rerun()

    # ── 計算單位能耗與超標判斷 ──────────────────────────────
    intensity = []
    for i in range(12):
        k, p = enb_u["kwh"][i], enb_u["production"][i]
        intensity.append(round(k / p, 2) if (k and p) else None)

    valid_vals = [v for v in intensity if v is not None]
    avg_intensity = round(sum(valid_vals) / len(valid_vals), 2) if valid_vals else 0

    exceed_flags = []
    for i in range(12):
        v, up, low = intensity[i], enb_u["adj_upper"][i], enb_u["adj_lower"][i]
        exceed_flags.append(
            v is not None and up is not None and low is not None and (v > up or v < low)
        )

    k1, k2, k3 = st.columns(3)
    k1.metric("年平均單位能耗", f"{avg_intensity:,.2f} kWh/噸")
    k2.metric("⚠️ 超出基線月份數", f"{sum(exceed_flags)} 個月")
    k3.metric("已填報月份數", f"{len(valid_vals)} / 12")

    # ── 折線圖 ──────────────────────────────────────────────
    fig_u = go.Figure()
    _enbcf = st.session_state.get("fmt", {}).get("enb_chart_font_size", 13)
    fig_u.add_trace(go.Scatter(x=MONTH_LABELS, y=intensity, name="單位能耗(kWh/噸)",
                                mode="lines+markers", line=dict(color="#22c55e", width=3)))
    fig_u.add_trace(go.Scatter(x=MONTH_LABELS, y=enb_u["std"], name="能源標準基線",
                                mode="lines", line=dict(color="#fbbf24", width=2, dash="dot")))
    fig_u.add_trace(go.Scatter(x=MONTH_LABELS, y=enb_u["adj_upper"], name="基線調整上限",
                                mode="lines", line=dict(color="#ef4444", width=2)))
    fig_u.add_trace(go.Scatter(x=MONTH_LABELS, y=enb_u["adj_lower"], name="基線調整下限",
                                mode="lines", line=dict(color="#ef4444", width=2)))
    fig_u.update_layout(title=dict(text=f"{_ey} 年每月單位產量耗能", x=0.5,
                         font=dict(size=st.session_state.get("fmt",{}).get("enb_title_size", 16))),
                         xaxis=dict(tickfont=dict(size=_enbcf)), yaxis=dict(tickfont=dict(size=_enbcf)),
                         legend=dict(font=dict(size=_enbcf)),
                         height=420, plot_bgcolor="white", paper_bgcolor="white", hovermode="x unified")
    st.plotly_chart(fig_u, use_container_width=True)

    # ── 資料表 ──────────────────────────────────────────────
    st.divider()
    df_u = pd.DataFrame({
        "月份": MONTH_LABELS,
        "用電量(kWh)": [f"{v:,.0f}" if v else "—" for v in enb_u["kwh"]],
        "產量(噸)": [f"{v:,.2f}" if v else "—" for v in enb_u["production"]],
        "單位能耗(kWh/噸)": [f"{v:,.2f}" if v is not None else "—" for v in intensity],
        "能源標準基線": [f"{v:,.1f}" if v is not None else "—" for v in enb_u["std"]],
        "基線調整上限": [f"{v:,.1f}" if v is not None else "—" for v in enb_u["adj_upper"]],
        "基線調整下限": [f"{v:,.1f}" if v is not None else "—" for v in enb_u["adj_lower"]],
    })
    # v3.10（D2-a＋U-B＋E1）：表格縮小放左邊（備註移到右邊卡片），差異分析改成右邊卡片；
    # 修改模式時卡片下方有「編輯差異分析」（選月份編輯），取代原本 12 個月展開清單
    enb_u.setdefault("note", [""] * 12)
    _items = _enb_flag_items(MONTHS, intensity, exceed_flags, enb_u["reason"], enb_u["action"], enb_u["note"])
    # v3.10（X3）：逐月數據與差異分析包在同一個展開區（預設展開），標題列顯示超標／待填寫月數，收起時也看得到
    st.markdown(DASH_CARD_CSS, unsafe_allow_html=True)   # 展開區標題 16px 粗體深藍（與儀表板一致）
    _nx = sum(1 for _it in _items if _it["exceed"]); _nt = sum(1 for _it in _items if _it["exceed"] and not _it["reason"])
    with st.expander(f"逐月數據與差異分析　｜　超標 {_nx}　待填 {_nt}", expanded=True):
        _tcol, _dcol = st.columns([60, 40], gap="medium")
        with _tcol:
            st.markdown("**逐月數據**")
            st.markdown(_enb_eq_table_html(df_u, "單位能耗(kWh/噸)", _items), unsafe_allow_html=True)
        with _dcol:
            st.markdown("**差異分析**")
            st.markdown(_enb_eq_cards_html(_items, MONTHS, intensity, enb_u["adj_upper"], enb_u["adj_lower"], enb_u["std"],
                                           fb=lambda x: f"{x:,.1f}", cmp_label="比標準", show_notes=True),
                        unsafe_allow_html=True)
            if st.session_state["edit_mode"]:
                _enb_diff_editor("eu", _ey, enb_u, MONTHS, exceed_flags, "monthly_unit")
    _enb_admin_box("unit")

# ─────────────────────────────────────────────────────────────────────────────
# ── 頁面：能源基線追蹤－整廠用電量
# ─────────────────────────────────────────────────────────────────────────────
elif menu == "能源基線追蹤-整廠用電量":
    st.subheader("⚡ 能源基線追蹤－整廠用電量")
    st.caption("比較本年度整廠用電量與上年度同期基線及基線調整範圍")
    st.markdown(f"""
    <style>
    div[data-testid="stMetricValue"] {{ font-size: {st.session_state.get("fmt", {}).get("enb_title_size", 16)}px; }}
    </style>
    """, unsafe_allow_html=True)

    MONTHS = list(range(1, 13))
    MONTH_LABELS = [f"{m}月" for m in MONTHS]
    _ey, _eyd, enb_p = _enb_page_header("plant")         # v3.8：年份選單（2026 起由原始數據計算）
    if enb_p is None:
        _enb_admin_box("plant")
        st.stop()
    enb_p.setdefault("reason", [""] * 12)
    enb_p.setdefault("action", [""] * 12)

    # ── 修改模式：逐月填報表單 ──────────────────────────────
    if st.session_state["edit_mode"]:
        with st.expander("✏️ 編輯整廠用電量與基線設定", expanded=False):
            with st.form(f"enb_plant_form_{_ey}"):
                cols = st.columns(4)
                new_actual, new_base, new_up, new_low = [], [], [], []
                for i, m in enumerate(MONTHS):
                    with cols[i % 4]:
                        st.markdown(f"**{m} 月**")
                        new_actual.append(st.number_input(
                            "本年度整廠電量(kWh)", min_value=0.0,
                            value=float(enb_p["actual"][i] or 0), key=f"pl_act_{_ey}_{m}"))
                        new_base.append(st.number_input(
                            "上年度基線(kWh)", min_value=0.0,
                            value=float(enb_p["baseline_prev"][i] or 0), key=f"pl_base_{_ey}_{m}"))
                        new_up.append(st.number_input(
                            "基線調整上限(kWh)", min_value=0.0,
                            value=float(enb_p["adj_upper"][i] or 0), key=f"pl_up_{_ey}_{m}"))
                        new_low.append(st.number_input(
                            "基線調整下限(kWh)", min_value=0.0,
                            value=float(enb_p["adj_lower"][i] or 0), key=f"pl_low_{_ey}_{m}"))
                        st.divider()
                if st.form_submit_button("💾 儲存整廠用電量設定", use_container_width=True):
                    enb_p["actual"], enb_p["baseline_prev"] = new_actual, new_base
                    enb_p["adj_upper"], enb_p["adj_lower"] = new_up, new_low
                    _enb_mark_edited(_ey, "plant")
                    save_enb(st.session_state["enb"])
                    st.success("✅ 已儲存！")
                    st.rerun()

    # ── 計算差值與超標判斷 ──────────────────────────────────
    diff, exceed_flags = [], []
    for i in range(12):
        a, up, low = enb_p["actual"][i], enb_p["adj_upper"][i], enb_p["adj_lower"][i]
        if a is None or up is None or low is None:
            diff.append(None); exceed_flags.append(False)
        else:
            diff.append(round(a - up, 1))
            exceed_flags.append(a > up or a < low)

    valid_actual = [v for v in enb_p["actual"] if v is not None]
    avg_actual = round(sum(valid_actual) / len(valid_actual), 0) if valid_actual else 0

    k1, k2, k3 = st.columns(3)
    k1.metric("年平均整廠用電量", f"{avg_actual:,.0f} kWh")
    k2.metric("⚠️ 超出基線月份數", f"{sum(exceed_flags)} 個月")
    k3.metric("已填報月份數", f"{len(valid_actual)} / 12")

    # ── 折線圖 ──────────────────────────────────────────────
    fig_p = go.Figure()
    _enbcf2 = st.session_state.get("fmt", {}).get("enb_chart_font_size", 13)
    fig_p.add_trace(go.Scatter(x=MONTH_LABELS, y=enb_p["actual"], name="本年度整廠電量(kWh)",
                                mode="lines+markers", line=dict(color="#22c55e", width=3)))
    fig_p.add_trace(go.Scatter(x=MONTH_LABELS, y=enb_p["baseline_prev"], name="能源標準基線-上年度",
                                mode="lines", line=dict(color="#fbbf24", width=2, dash="dot")))
    fig_p.add_trace(go.Scatter(x=MONTH_LABELS, y=enb_p["adj_upper"], name="基線調整上限",
                                mode="lines", line=dict(color="#ef4444", width=2)))
    fig_p.add_trace(go.Scatter(x=MONTH_LABELS, y=enb_p["adj_lower"], name="基線調整下限",
                                mode="lines", line=dict(color="#ef4444", width=2)))
    fig_p.update_layout(title=dict(text=f"{_ey} 年整廠用電量", x=0.5,
                         font=dict(size=st.session_state.get("fmt",{}).get("enb_title_size", 16))),
                         xaxis=dict(tickfont=dict(size=_enbcf2)), yaxis=dict(tickfont=dict(size=_enbcf2)),
                         legend=dict(font=dict(size=_enbcf2)),
                         height=420, plot_bgcolor="white", paper_bgcolor="white", hovermode="x unified")
    st.plotly_chart(fig_p, use_container_width=True)

    # ── 資料表 ──────────────────────────────────────────────
    st.divider()
    df_p = pd.DataFrame({
        "月份": MONTH_LABELS,
        "本年度整廠電量(kWh)": [f"{v:,.0f}" if v is not None else "—" for v in enb_p["actual"]],
        "能源標準基線-上年度(kWh)": [f"{v:,.0f}" if v is not None else "—" for v in enb_p["baseline_prev"]],
        "基線調整上限(kWh)": [f"{v:,.1f}" if v is not None else "—" for v in enb_p["adj_upper"]],
        "基線調整下限(kWh)": [f"{v:,.1f}" if v is not None else "—" for v in enb_p["adj_lower"]],
        "與調整上限差值(kWh)": [f"{v:,.1f}" if v is not None else "—" for v in diff],
    })
    # v3.10（D2-a＋E1）：表格縮小放左邊，差異分析改成右邊卡片；比較值是「本年度整廠電量」，
    # 「比上年度」以能源標準基線-上年度計算；修改模式時卡片下方有「編輯差異分析」
    _items = _enb_flag_items(MONTHS, enb_p["actual"], exceed_flags, enb_p["reason"], enb_p["action"])
    # v3.10（X3）：逐月數據與差異分析包在同一個展開區（預設展開），標題列顯示超標／待填寫月數，收起時也看得到
    st.markdown(DASH_CARD_CSS, unsafe_allow_html=True)   # 展開區標題 16px 粗體深藍（與儀表板一致）
    _nx = sum(1 for _it in _items if _it["exceed"]); _nt = sum(1 for _it in _items if _it["exceed"] and not _it["reason"])
    with st.expander(f"逐月數據與差異分析　｜　超標 {_nx}　待填 {_nt}", expanded=True):
        _tcol, _dcol = st.columns([63, 37], gap="medium")
        with _tcol:
            st.markdown("**逐月數據**")
            st.markdown(_enb_eq_table_html(df_p, "本年度整廠電量(kWh)", _items), unsafe_allow_html=True)
        with _dcol:
            st.markdown("**差異分析**")
            st.markdown(_enb_eq_cards_html(_items, MONTHS, enb_p["actual"], enb_p["adj_upper"], enb_p["adj_lower"],
                                           enb_p["baseline_prev"], fv=lambda x: f"{x:,.0f}", fb=lambda x: f"{x:,.1f}",
                                           fd=lambda x: f"{x:,.1f}", unit_sfx=" kWh", cmp_label="比上年度"),
                        unsafe_allow_html=True)
            if st.session_state["edit_mode"]:
                _enb_diff_editor("pl", _ey, enb_p, MONTHS, exceed_flags, "plant")
    _enb_admin_box("plant")

# ─────────────────────────────────────────────────────────────────────────────
# ── 頁面：能源基線追蹤－重大能源使用設備（個別設備，動態偵測）
# ─────────────────────────────────────────────────────────────────────────────
elif menu in ("能源基線追蹤-大型攪拌機系統單位產量耗能", "能源基線追蹤-研磨機系統能源效率"):
    # v3.8：原「重大設備」頁拆成大型攪拌機、研磨機兩頁，各自有年份選單；資料只透過上傳 Excel 更新（沿用原本不提供網頁編輯）
    _item = "mixer" if "攪拌機" in menu else "grinder"
    st.subheader(f"⚡ 能源基線追蹤－{ENB_ITEMS[_item]}")
    st.caption("重大能源使用設備的能源基線追蹤。資料來自上傳的「各項能源基線追蹤表」Excel，由管理員在「🔒 能源基線資料管理」更新。")
    st.markdown(f"""
    <style>
    div[data-testid="stMetricValue"] {{ font-size: {st.session_state.get("fmt", {}).get("enb_title_size", 16)}px; }}
    </style>
    """, unsafe_allow_html=True)
    _ey, _eyd, eq = _enb_page_header(_item)
    if eq is None:
        _enb_admin_box(_item)
        st.stop()
    months = eq["months"]
    month_labels = [f"{m}月" for m in months]
    numerator, denominator = eq["numerator"], eq["denominator"]
    ratio = [round(nu / de, 2) if (nu and de) else None for nu, de in zip(numerator, denominator)]
    valid_ratio = [v for v in ratio if v is not None]
    avg_ratio = round(sum(valid_ratio) / len(valid_ratio), 2) if valid_ratio else 0
    exceed_flags = [v is not None and up is not None and low is not None and (v > up or v < low)
                    for v, up, low in zip(ratio, eq["adj_upper"], eq["adj_lower"])]
    _unit = f"{eq['numerator_label']} / {eq['denominator_label']}"
    k1, k2, k3 = st.columns(3)
    k1.metric("年度平均", f"{avg_ratio:,.2f}")
    k2.metric("⚠️ 超出基線月份數", f"{sum(exceed_flags)} 個月")
    k3.metric("已填報月份數", f"{len(valid_ratio)} / {len(months)}")
    fig_e = go.Figure()
    _enbcf3 = st.session_state.get("fmt", {}).get("enb_chart_font_size", 13)
    fig_e.add_trace(go.Scatter(x=month_labels, y=ratio, name=_unit,
                               mode="lines+markers", line=dict(color="#22c55e", width=3)))
    fig_e.add_trace(go.Scatter(x=month_labels, y=eq["std"], name="能源標準基線",
                               mode="lines", line=dict(color="#fbbf24", width=2, dash="dot")))
    fig_e.add_trace(go.Scatter(x=month_labels, y=eq["adj_upper"], name="基線調整上限",
                               mode="lines", line=dict(color="#ef4444", width=2)))
    fig_e.add_trace(go.Scatter(x=month_labels, y=eq["adj_lower"], name="基線調整下限",
                               mode="lines", line=dict(color="#ef4444", width=2)))
    fig_e.update_layout(title=dict(text=f"{_ey} 年{eq['title']}", x=0.5,
                                   font=dict(size=st.session_state.get("fmt", {}).get("enb_title_size", 16))),
                        xaxis=dict(tickfont=dict(size=_enbcf3)), yaxis=dict(tickfont=dict(size=_enbcf3)),
                        legend=dict(font=dict(size=_enbcf3)),
                        height=420, plot_bgcolor="white", paper_bgcolor="white", hovermode="x unified")
    st.plotly_chart(fig_e, use_container_width=True)
    st.divider()
    df_e = pd.DataFrame({
        "月份": month_labels,
        eq["numerator_label"]:   [f"{v:,.2f}" if v is not None else "—" for v in numerator],
        eq["denominator_label"]: [f"{v:,.2f}" if v is not None else "—" for v in denominator],
        _unit if len(_unit) < 30 else "比值": [f"{v:,.2f}" if v is not None else "—" for v in ratio],
        "能源標準基線": [f"{v:,.2f}" if v is not None else "—" for v in eq["std"]],
        "基線調整上限": [f"{v:,.2f}" if v is not None else "—" for v in eq["adj_upper"]],
        "基線調整下限": [f"{v:,.2f}" if v is not None else "—" for v in eq["adj_lower"]],
    })
    # v3.10（D2-a）：表格縮小放左邊，差異分析改成右邊卡片（只列超標或有說明的月份）
    _rs, _as = _enb_diff_from_dict(months, eq.get("diff", {}) or {})
    _items = _enb_flag_items(months, ratio, exceed_flags, _rs, _as)
    _ratio_col = _unit if len(_unit) < 30 else "比值"
    # v3.10（X3）：逐月數據與差異分析包在同一個展開區（預設展開），標題列顯示超標／待填寫月數，收起時也看得到
    st.markdown(DASH_CARD_CSS, unsafe_allow_html=True)   # 展開區標題 16px 粗體深藍（與儀表板一致）
    _nx = sum(1 for _it in _items if _it["exceed"]); _nt = sum(1 for _it in _items if _it["exceed"] and not _it["reason"])
    with st.expander(f"逐月數據與差異分析　｜　超標 {_nx}　待填 {_nt}", expanded=True):
        _tcol, _dcol = st.columns([63, 37], gap="medium")
        with _tcol:
            st.markdown("**逐月數據**")
            st.markdown(_enb_eq_table_html(df_e, _ratio_col, _items), unsafe_allow_html=True)
        with _dcol:
            st.markdown("**差異分析**")
            st.markdown(_enb_eq_cards_html(_items, months, ratio, eq["adj_upper"], eq["adj_lower"], eq["std"]),
                        unsafe_allow_html=True)
    _enb_admin_box(_item)

# ─────────────────────────────────────────────────────────────────────────────
# ── 頁面：能源基線資料管理（v3.8，僅管理員）
# ─────────────────────────────────────────────────────────────────────────────
elif menu == "能源基線資料管理":
    if not st.session_state.get("logged_in"):
        st.warning("請先登入管理員帳號")
        st.stop()
    st.subheader("📂 能源基線資料管理")
    st.caption("上傳整份「各項能源基線追蹤表」Excel：四個能源基線頁面的資料會依年度更新；原始檔原封不動保存在雲端，"
               "只有管理員能下載（與上傳檔完全相同）。各電號用電、各單位產量、各機台數據等限制資料只在本頁與各頁的管理員專區顯示。")
    _enb = st.session_state["enb"]
    _yrs = _enb.get("years", {})
    _KEYS = {"unit": "monthly_unit", "plant": "plant"}
    if _flash := st.session_state.pop("enb_flash", None):
        st.success(_flash)

    # ── 1. 目前網頁上的資料 ──
    st.markdown("#### 📊 目前網頁上的資料")
    _rows = []
    for _it, _nm in ENB_ITEMS.items():
        _tags = []
        for _y in enb_years_for(_it):
            _yd = _yrs[_y]
            _k = _KEYS.get(_it)
            _t = f"{_y}"
            if _k and (_yd.get("computed") or {}).get(_k):
                _t += "（計算）"
            if _k and (_yd.get("edited") or {}).get(_k):
                _t += "（網頁修改）"
            _tags.append(_t)
        _rows.append({"項目": _nm, "年度": "、".join(_tags) or "尚無資料"})
    st.dataframe(pd.DataFrame(_rows), hide_index=True, use_container_width=True)
    if _enb.get("migrated_from_legacy") and not _enb.get("files"):
        st.caption("ℹ️ 目前是舊版單一年度資料（暫放 2025 年）；上傳 Excel 後會依各分頁年度更新。")

    # ── 2. 上傳 Excel ──
    st.markdown("#### 📤 上傳各項能源基線追蹤表")
    if not st.session_state["edit_mode"]:
        st.info("請切換至「✏️ 修改模式」才能上傳。")
    else:
        _up = st.file_uploader("選擇 Excel（.xlsx）", type=["xlsx"],
                               key=f"enb_upload_{st.session_state.get('enb_up_ver', 0)}")
        if _up is not None:
            _bytes = _up.getvalue()
            _md5 = hashlib.md5(_bytes).hexdigest()
            _pc = st.session_state.get("enb_parse")
            if not _pc or _pc[0] != _md5:
                _res, _perr = parse_enb_workbook(_bytes)
                _pc = (_md5, _res, _perr)
                st.session_state["enb_parse"] = _pc
            _, _res, _perr = _pc
            if _perr:
                st.error(f"❌ {_perr}")
            else:
                _pyrs = _res["years"]
                st.markdown("**偵測結果**")
                _det = []
                for _it, _nm in ENB_ITEMS.items():
                    _ys = []
                    for _y in sorted(_pyrs, reverse=True):
                        if _enb_item_data(_pyrs[_y], _it):
                            _k = _KEYS.get(_it)
                            _ys.append(_y + ("（由原始數據計算）" if _k and (_pyrs[_y].get("computed") or {}).get(_k) else ""))
                    _det.append({"項目": _nm, "Excel 裡的年度": "、".join(_ys) or "—"})
                st.dataframe(pd.DataFrame(_det), hide_index=True, use_container_width=True)
                st.caption("公開分頁：" + "、".join(_res["perf_sheets"]))
                st.caption("限制分頁（僅管理員）：" + "、".join(
                    x + ("（隱藏）" if x in _res["hidden_sheets"] else "") for x in _res["restricted_sheets"]))
                for _w in _res["warnings"]:
                    st.warning(f"⚠️ {_w}")

                st.markdown("**要匯入的項目**（沒勾的項目維持網頁上現有的資料；原始檔一律保存）")
                _cc = st.columns(4)
                _pick = {}
                for _ci, (_it, _nm) in enumerate(ENB_ITEMS.items()):
                    _has = any(_enb_item_data(_pyrs[_y], _it) for _y in _pyrs)
                    _pick[_it] = _cc[_ci].checkbox(_nm, value=_has, disabled=not _has, key=f"enb_pick_{_it}_{_md5[:6]}")
                # 網頁修改過、將被覆蓋的項目
                _conf = []
                for _it, _on in _pick.items():
                    if not _on:
                        continue
                    _k = _KEYS.get(_it)
                    for _y in _pyrs:
                        if _enb_item_data(_pyrs[_y], _it) and _k and (_yrs.get(_y, {}).get("edited") or {}).get(_k):
                            _conf.append(f"{_y} 年 {ENB_ITEMS[_it]}（網頁修改於 {_yrs[_y]['edited'][_k]}）")
                _ok_conf = True
                if _conf:
                    st.warning("⚠️ 以下年度在網頁上修改過，匯入後會被 Excel 的內容取代：\n\n" + "\n".join(f"- {c}" for c in _conf))
                    _ok_conf = st.checkbox("我確認以 Excel 覆蓋這些網頁修改", key=f"enb_conf_{_md5[:6]}")
                if st.button("✅ 匯入並保存原始檔", type="primary", use_container_width=True,
                             disabled=not _ok_conf, key="enb_import_go"):
                    _meta, _serr = enb_store_file(_bytes, _up.name)
                    if _serr:
                        st.error(f"❌ {_serr}（資料沒有匯入）")
                    else:
                        _src_lbl = f"{_up.name}（{_meta['uploaded_at']} 上傳）"
                        _done = []
                        for _it, _on in _pick.items():
                            if not _on:
                                continue
                            for _y, _pyd in _pyrs.items():
                                _dat = _enb_item_data(_pyd, _it)
                                if not _dat:
                                    continue
                                _yd = _yrs.setdefault(_y, {})
                                _k = _KEYS.get(_it)
                                if _k:
                                    _yd[_k] = _dat
                                    _yd.setdefault("computed", {})[_k] = bool((_pyd.get("computed") or {}).get(_k))
                                    (_yd.get("edited") or {}).pop(_k, None)
                                    _sh = "各年度整廠用電／各年度整廠產量（計算）" if _yd["computed"][_k] else (_pyd.get("_sheet") or {}).get(_it, "")
                                else:
                                    _kw = ENB_EQ_KEYWORD[_it]
                                    _yd["equipment"] = [e for e in (_yd.get("equipment") or []) if _kw not in str(e.get("title", ""))] + [_dat]
                                    _sh = (_pyd.get("_sheet") or {}).get(_it, "")
                                _yd.setdefault("sources", {})[_it] = f"{_sh} — {_src_lbl}"
                                _done.append(f"{_y} {ENB_ITEMS[_it]}")
                        _enb.setdefault("files", []).append(_meta)
                        _enb.pop("migrated_from_legacy", None)
                        save_enb(_enb)
                        log_activity("能源基線上傳", f"{_up.name}（{_meta['size'] / 1024:,.0f} KB）；匯入：{'、'.join(_done) or '無（只保存原始檔）'}")
                        st.session_state["enb_flash"] = (f"✅ 已保存原始檔並匯入 {len(_done)} 項："
                                                         f"{'、'.join(_done) or '（未匯入資料，只保存原始檔）'}"
                                                         + ("" if _meta["where"] == "cloud" else "（未設定 Supabase，原始檔只存在本機）"))
                        st.session_state.pop("enb_parse", None)
                        st.session_state["enb_up_ver"] = st.session_state.get("enb_up_ver", 0) + 1
                        st.rerun()

    # ── 3. 原始檔版本 ──
    st.markdown("#### 🗂️ 原始檔版本（最新在上）")
    _files = _enb.get("files") or []
    if not _files:
        st.info("尚未上傳過原始檔。")
    else:
        for _i, _m in enumerate(reversed(_files)):
            with st.container(border=True):
                _c1, _c2 = st.columns([3, 2], vertical_alignment="center")
                _c1.markdown(f"**{_m['name']}**" + ("　🆕 最新" if _i == 0 else "")
                             + f"<br><span style='font-size:0.85em;color:#64748b'>上傳於 {_m['uploaded_at']}｜"
                               f"{_m['size'] / 1024:,.0f} KB｜MD5 {_m['md5']}｜{'☁️ 雲端' if _m.get('where') == 'cloud' else '💾 本機'}</span>",
                             unsafe_allow_html=True)
                with _c2:
                    _enb_download_button(_m, f"ver_{_m['key']}")
                    if _ver_delete_ui(_m, _i == 0, _files, lambda: save_enb(_enb), "能源基線", f"enb_{_m['key']}"):
                        st.session_state["enb_flash"] = f"🗑️ 已刪除 {_m['uploaded_at']} 上傳的「{_m['name']}」"
                        st.rerun()

        # ── 4. 限制資料檢視 ──
        st.markdown("#### 🔒 原始數據檢視（限制資料）")
        _vm = st.selectbox("原始檔版本", list(reversed(_files)), format_func=lambda m: f"{m['name']}（{m['uploaded_at']}）",
                           key="enb_view_ver")
        if st.toggle("載入並顯示原始檔內容", key="enb_view_on"):
            _raw, _rerr = _enb_get_raw(_vm)
            if _rerr:
                st.error(f"❌ {_rerr}")
            else:
                _xls = pd.ExcelFile(BytesIO(_raw))
                _sheet = st.selectbox("工作表", _xls.sheet_names, key="enb_view_sheet")
                _df = pd.read_excel(_xls, sheet_name=_sheet, header=None).dropna(how="all").dropna(axis=1, how="all")
                st.dataframe(_df.astype(str).replace({"nan": "", "None": ""}), hide_index=True, use_container_width=True)

    # ── 5. 年度用電（v3.10，全廠能耗儀表板用）──
    st.divider()
    st.markdown("#### 📊 年度用電（全廠能耗儀表板）")
    st.caption("上傳「重大能源使用設備評估表」Excel：只讀「表8.用電度數統計」（各年度、各廠區每月用電）、"
               "「表5、XXXX年各系統耗能佔比分析(電力)」右邊的「各項能源耗能占比」（汽油、柴油、外購電力 kWh）"
               "與「表1、基本資料表」（樓地板面積）。匯入後，全廠能耗儀表板可依年份切換。勾選的年度會整年取代，沒勾的年度保留。")
    if _ppf := st.session_state.pop("pp_flash", None):
        st.success(_ppf)
    _pp = st.session_state.get("plant_power") or {}
    _ppy = _pp.get("years") or {}
    if _ppy:
        _r = []
        for _y in sorted(_ppy):
            _pl = _ppy[_y]["plants"]
            _d = {"年度": _y, "月份": f"1–{_ppy[_y]['months']} 月"}
            _d.update({k: f"{sum(v):,.0f}" for k, v in _pl.items()})
            _d["全廠合計(kWh)"] = f"{sum(sum(v) for v in _pl.values()):,.0f}"
            _en = (_pp.get("energy") or {}).get(_y)
            _d["各項能源合計(kWh)"] = f"{sum(_en.values()):,.2f}" if _en else "—"
            _r.append(_d)
        st.dataframe(pd.DataFrame(_r), hide_index=True, use_container_width=True)
        st.caption(f"樓地板面積 {(_pp.get('floor_area') or FLOOR_AREA):,.2f} ㎡｜最後匯入 {_pp.get('updated_at', '—')}｜來源 {_pp.get('source', '—')}")
    else:
        st.info("尚未匯入年度用電；全廠能耗儀表板目前維持原本的畫面。")
    if not st.session_state["edit_mode"]:
        st.info("請切換至「✏️ 修改模式」才能上傳。")
    else:
        _pup = st.file_uploader("選擇評估表 Excel（.xlsx）", type=["xlsx"],
                                key=f"pp_upload_{st.session_state.get('pp_up_ver', 0)}")
        if _pup is not None:
            _pb = _pup.getvalue()
            _pmd5 = hashlib.md5(_pb).hexdigest()
            _ppc = st.session_state.get("pp_parse")
            if not _ppc or _ppc[0] != _pmd5:
                _ppc = (_pmd5,) + parse_plant_power_workbook(_pb)
                st.session_state["pp_parse"] = _ppc
            _pres, _perr = _ppc[1], _ppc[2]
            if _perr:
                st.error(f"❌ {_perr}")
            else:
                for _w in _pres["warnings"]:
                    st.warning(f"⚠️ {_w}")
                _dr = []
                for _y in sorted(_pres["years"]):
                    _pl = _pres["years"][_y]["plants"]
                    _d = {"年度": _y, "月份": f"1–{_pres['years'][_y]['months']} 月"}
                    _d.update({k: f"{sum(v):,.0f}" for k, v in _pl.items()})
                    _d["全廠合計(kWh)"] = f"{sum(sum(v) for v in _pl.values()):,.0f}"
                    _en = (_pres.get("energy") or {}).get(_y)
                    _d["各項能源合計(kWh)"] = f"{sum(_en.values()):,.2f}" if _en else "（無表5）"
                    _d["網頁上已有"] = "是（會取代）" if _y in _ppy else "否（新增）"
                    _dr.append(_d)
                _fa = f"{_pres['floor_area']:,.2f} ㎡" if _pres["floor_area"] else "找不到，沿用目前值"
                st.markdown(f"**偵測結果**（樓地板面積：{_fa}）")
                st.dataframe(pd.DataFrame(_dr), hide_index=True, use_container_width=True)
                _pick = st.multiselect("要匯入的年度", sorted(_pres["years"]), default=sorted(_pres["years"]), key="pp_pick")
                if st.button("✅ 匯入勾選的年度", type="primary", disabled=not _pick, key="pp_import"):
                    _new = dict(_pp) if _pp else {}
                    _new["years"] = dict(_ppy)
                    for _y in _pick:
                        _new["years"][_y] = _pres["years"][_y]
                    if _pres["floor_area"]:
                        _new["floor_area"] = _pres["floor_area"]
                    _new["energy"] = dict(_pp.get("energy") or {})       # 各項能源耗能：勾選的年度整年取代
                    for _y in _pick:
                        if _y in (_pres.get("energy") or {}):
                            _new["energy"][_y] = _pres["energy"][_y]
                    _new["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                    _new["source"] = _pup.name
                    _ok, _e = save_plant_power(_new)
                    st.session_state["plant_power"] = _new
                    log_activity("年度用電匯入", f"{_pup.name}；年度：{'、'.join(_pick)}")
                    st.session_state["pp_flash"] = (f"✅ 已匯入 {'、'.join(_pick)} 年的年度用電"
                                                    + ("（已同步到雲端）" if _ok else f"（⚠️ 只存在伺服器，未同步到雲端：{_e}）"))
                    st.session_state.pop("pp_parse", None)
                    st.session_state["pp_up_ver"] = st.session_state.get("pp_up_ver", 0) + 1
                    st.rerun()

# ─────────────────────────────────────────────────────────────────────────────
# ── 頁面四：從 Excel 重新載入
# ─────────────────────────────────────────────────────────────────────────────
elif "Excel" in menu:
    st.subheader("🔄 從 Excel 重新載入資料")

    # ── Excel 合併匯入（逐台勾選）：只新增與更新勾選的設備，照片不動、不刪除網頁設備 ──
    st.markdown("#### 📥 Excel 合併匯入")
    st.caption("上傳新的評估表 Excel，逐台比對網頁目前的設備：新增的設備加入清單，數值有變動的由您勾選才套用；"
               "照片一律保留，網頁有、Excel 沒有的設備不會刪除。合併後請到同步頁「上傳到 Supabase」才會存到雲端。")
    if _mg_msg := st.session_state.pop("merge_flash", None):
        st.success(_mg_msg)
    if not st.session_state["edit_mode"]:
        st.info("請切換至「✏️ 修改模式」才能使用合併匯入。")
    else:
        _mg_up = st.file_uploader("選擇評估表 Excel（.xlsx）", type=["xlsx"],
                                  key=f"merge_xlsx_{st.session_state.get('merge_up_ver', 0)}")
        if _mg_up is not None:
            _mg_bytes = _mg_up.getvalue()
            _mg_hash = hashlib.md5(_mg_bytes).hexdigest()
            # v3.8：這份評估表可一併保存為原始檔（供下方「合併回 Excel」當底稿，管理員可下載原檔）
            _seu_list = st.session_state.setdefault("seu_files", seu_files_load())
            if any(f_.get("md5") == _mg_hash for f_ in _seu_list):
                st.caption("📁 這份 Excel 已保存為評估表原始檔。")
            elif st.button("💾 同時保存為評估表原始檔", key=f"seu_save_from_merge_{_mg_hash[:6]}"):
                _sm, _se = enb_store_file(_mg_bytes, _mg_up.name, prefix="seu_")
                if _se:
                    st.error(f"❌ {_se}")
                else:
                    _seu_list.append(_sm); seu_files_save(_seu_list)
                    log_activity("評估表原始檔保存", f"{_mg_up.name}（{_sm['size'] / 1024:,.0f} KB）")
                    st.success(f"✅ 已保存為評估表原始檔（{_sm['uploaded_at']}）")
            _mg_cache = st.session_state.get("merge_parse")
            if not _mg_cache or _mg_cache[0] != _mg_hash:
                try:
                    _xl, _miss = read_excel_for_merge(_mg_bytes)
                    _mg_cache = (_mg_hash, _xl, _miss, None)
                except Exception as e:
                    _mg_cache = (_mg_hash, [], [], f"{type(e).__name__}: {e}")
                st.session_state["merge_parse"] = _mg_cache
                st.session_state["merge_sel"] = None; st.session_state["merge_ed_ver"] = 0
            _, _xl, _miss, _xl_err = _mg_cache
            _db = st.session_state["db"]
            if _xl_err:
                st.error(f"❌ 無法讀取這份 Excel：{_xl_err}")
            elif not _xl:
                st.error("❌ 這份 Excel 讀不到任何設備，請確認是「重大能源使用設備評估表」（表4-1～表4-5）。")
            else:
                if _miss:
                    st.warning("⚠️ Excel 缺少分頁：" + "、".join(_miss) + "（這些系統不會比對）")
                from collections import Counter as _Ctr
                _dupc = _Ctr((x["系統別"], _mnorm(x["設備編號"])) for x in _xl if _has_real_code(x))
                _dups = [f"{c}（{n} 台）" for (_, c), n in _dupc.items() if n > 1]
                if _dups:
                    st.warning("⚠️ Excel 內有重複的設備編號，會優先與內容相同的網頁設備配對：" + "、".join(_dups))
                _items, _n_same, _web_only, _fills, _pairs = compare_excel_with_db(_xl, _db)
                _n_new = sum(1 for it in _items if it["kind"] == "new")
                _n_chg = len(_items) - _n_new
                _m1, _m5, _m2, _m3, _m4 = st.columns(5)
                _m1.metric("🟢 新增", f"{_n_new} 台")
                _m5.metric("🟣 對應", f"{len(_pairs)} 台")
                _m2.metric("🟡 數值有變動", f"{_n_chg} 台")
                _m3.metric("⚪ 相同", f"{_n_same} 台")
                _m4.metric("⚫ 網頁有、Excel 無", f"{len(_web_only)} 台")
                st.caption(f"Excel 共 {len(_xl)} 台，網頁目前 {len(_db)} 台。")
                _do_fill = False
                if _fills:
                    with st.container(border=True):
                        st.markdown(f"🔵 **補填：{len(_fills)} 台**網頁空白的「能效改善頻率」「改善執行難易度」"
                                    "或功率／運轉時數算式（例如 Excel 的 =6*23*12，數值相同才補），"
                                    "會以 Excel 的內容填入（網頁已有的不會被蓋掉）。")
                        _do_fill = st.checkbox("一併補填", value=True, key="merge_do_fill")

                # 🟣 對應：可能是同一台（編號或位置不同）——左邊網頁現有（保留照片）、右邊 Excel，差異反黃
                _pair_pick = []
                if _pairs:
                    st.markdown(f"<div style='color:#7c3aed;font-weight:600;margin-top:8px'>🟣 可能是同一台（編號或位置不同）"
                                f"{len(_pairs)} 台</div>", unsafe_allow_html=True)
                    st.caption("同系統、同名稱、同部門、同棟別、同功率，但編號或位置不同。每組可選："
                               "「以網頁為準」網頁那台完全不動（只補填空白的頻率／難易度），但下次上傳同一份 Excel 這組還會再出現；"
                               "「以 Excel 為準」網頁那台改成 Excel 的編號與資料，照片保留；"
                               "「不對應」視為兩台不同設備：網頁那台保留不動，Excel 那台另外新增一台（沒有照片）。綠框是合併後會留下的資料。"
                               "預設：型式相同的以 Excel 為準，有 ⚠️ 的以網頁為準（什麼都不改，最保險）。")
                    _P_WEB, _P_XL, _P_NONE = "以網頁為準", "以 Excel 為準", "不對應"
                    _pk = lambda k: f"merge_pdir_{_mg_hash[:8]}_{k}"
                    _pa, _pb, _pc, _ = st.columns([1, 1, 1, 1])
                    for _btn, _lab, _val, _bk in ((_pa, "全部以網頁為準", _P_WEB, "merge_pair_web"),
                                                  (_pb, "全部以 Excel 為準", _P_XL, "merge_pair_xl"),
                                                  (_pc, "全部不對應", _P_NONE, "merge_pair_none")):
                        if _btn.button(_lab, use_container_width=True, key=_bk):
                            for k in range(len(_pairs)):
                                st.session_state[_pk(k)] = _val
                    def _side(r, dfields, show_photo, state="", tag_txt=None):
                        def hl(f, txt):
                            t = _html.escape(txt)
                            return (f"<span style='background:#fef3c7;color:#92400e;border-radius:3px;padding:0 3px'>{t}</span>"
                                    if f in dfields else t)
                        nm_ = " ".join(str(r.get("設備名稱") or "").split())
                        code = str(r.get("設備編號") or "").strip() if _has_real_code(r) or show_photo else ""
                        code = code if code else "（無編號）"
                        cam = " 📷" if show_photo and r.get("外觀照片") else ""
                        sub = " ".join(x for x in (hl("設備部門", str(r.get("設備部門") or "")),
                                                   hl("所在棟別", str(r.get("所在棟別") or "")),
                                                   hl("所在樓層", " ".join(str(r.get("所在樓層") or "").split())),
                                                   f"{_mnorm(r.get('消耗功率(kW)'))}kW") if x)
                        typ = " ".join(str(r.get("設備型式") or "").split())
                        if state == "keep":
                            box = "border:1.5px solid #16a34a;background:#f0fdf4;border-radius:6px;padding:4px 8px;"
                            tag = ("<div style='font-size:11.5px;color:#16a34a;font-weight:600'>"
                                   + (tag_txt or ("保留" if show_photo else "採用（照片保留）")) + "</div>")
                        elif state == "drop":
                            box, tag = "opacity:.45;border:1.5px solid transparent;padding:4px 8px;", ""
                        else:
                            box, tag = "border:1.5px solid transparent;padding:4px 8px;", ""
                        return (f"<div style='font-size:14px;line-height:1.5;{box}'>{tag}{_html.escape(nm_)} {hl('設備編號', code)}{cam}"
                                f"<br><span style='color:#64748b;font-size:12.5px'>{sub}<br>型式 {hl('設備型式', typ or '—')}</span></div>")
                    _main = {"設備編號", "所在棟別", "所在樓層", "設備型式", "設備部門"}
                    for k, pr in enumerate(_pairs):
                        r_w, x_e = _db[pr["db"]], _xl[pr["xl"]]
                        dfields = {f for f, _, _ in pr["diffs"]}
                        if not _has_real_code(x_e):
                            dfields.discard("設備編號")
                        with st.container(border=True):
                            if _pk(k) not in st.session_state:
                                st.session_state[_pk(k)] = _P_XL if pr["default"] else _P_WEB
                            _dir = st.radio("對應方式", [_P_WEB, _P_XL, _P_NONE], key=_pk(k), horizontal=True,
                                            label_visibility="collapsed")
                            if _dir == _P_XL:
                                _pair_pick.append(pr); _sw, _sx = "drop", "keep"
                            elif _dir == _P_WEB:
                                _pair_pick.append(dict(pr, kind="pair_web")); _sw, _sx = "keep", "drop"
                            else:
                                _pair_pick.append(dict(pr, kind="new", dup=False)); _sw, _sx = "keep", "keep"
                            c1, c2, c3 = st.columns([4, 0.4, 4], vertical_alignment="center")
                            c1.markdown(_side(r_w, dfields, True, _sw), unsafe_allow_html=True)
                            c2.markdown("<div style='text-align:center;font-size:18px'>"
                                        + ("＋" if _dir == _P_NONE else "→") + "</div>", unsafe_allow_html=True)
                            c3.markdown(_side(x_e, dfields, False, _sx,
                                              "另新增一台（沒有照片）" if _dir == _P_NONE else None), unsafe_allow_html=True)
                            _other = [f"{_MERGE_LABEL.get(f, f)} {a or '（空白）'} → {b or '（空白）'}"
                                      for f, a, b in pr["diffs"] if f not in _main]
                            _note = ("⚠️ " + pr["warn"]) if pr["warn"] else ""
                            if _other or _note:
                                st.caption("　".join(x for x in (_note, ("其他差異：" + "；".join(_other)) if _other else "") if x))

                if _items:
                    # 勾選狀態：預設「新增」勾選、「變動」不勾選（保留網頁資料）；按全選鈕時改寫這裡並重建表格
                    if st.session_state.get("merge_sel") is None or len(st.session_state["merge_sel"]) != len(_items):
                        st.session_state["merge_sel"] = [it["kind"] == "new" and not it["dup"] for it in _items]
                    _sel = st.session_state["merge_sel"]
                    def _fmt_diff(it):
                        return "；".join(f"{_MERGE_LABEL.get(f, f)} {a or '（空白）'} → {b or '（空白）'}" for f, a, b in it["diffs"])
                    _rows = []
                    for k, it in enumerate(_items):
                        x = _xl[it["xl"]]
                        _rows.append({
                            "套用": _sel[k],
                            "狀態": "🟢 新增" if it["kind"] == "new" else "🟡 變動",
                            "系統別": x.get("系統別"),
                            "設備名稱": " ".join(str(x.get("設備名稱") or "").split()),
                            "設備編號": x.get("設備編號") if _has_real_code(x) else
                                        (str(_db[it["db"]].get("設備編號") or "") if it["db"] is not None else "（無編號）"),
                            "棟別／樓層": f"{x.get('所在棟別') or ''} {x.get('所在樓層') or ''}".strip(),
                            "變動內容": _fmt_diff(it) if it["kind"] == "change" else "",
                            "提醒": "⚠️ 可能與網頁現有設備重複" if it["dup"] else "",
                        })
                    _df = pd.DataFrame(_rows)
                    if any(it["dup"] for it in _items):
                        st.warning("⚠️ 標示「可能與網頁現有設備重複」的設備：網頁上有同名稱或同編號、但比對不到的設備"
                                   "（例如在網頁上改過名稱、部門或位置）。這些預設不勾選，加入前請先確認，以免多出重複的設備。")
                    _ed = st.data_editor(
                        _df, key=f"merge_editor_{st.session_state.get('merge_ed_ver', 0)}",
                        hide_index=True, use_container_width=True,
                        disabled=[c for c in _df.columns if c != "套用"],
                        column_config={"套用": st.column_config.CheckboxColumn("套用", width="small"),
                                       "變動內容": st.column_config.TextColumn("變動內容", width="large")})
                    _cur = [bool(v) for v in _ed["套用"].tolist()]
                    _b1, _b2, _b3 = st.columns(3)
                    def _set_sel(fn):
                        st.session_state["merge_sel"] = [fn(it, _cur[k]) for k, it in enumerate(_items)]
                        st.session_state["merge_ed_ver"] = st.session_state.get("merge_ed_ver", 0) + 1
                        st.rerun()
                    if _b1.button("全選新增", use_container_width=True, key="merge_all_new"):
                        _set_sel(lambda it, v: True if it["kind"] == "new" and not it["dup"] else v)   # 可能重複的不自動勾
                    if _b2.button("全選變動", use_container_width=True, key="merge_all_chg"):
                        _set_sel(lambda it, v: True if it["kind"] == "change" else v)
                    if _b3.button("全部取消", use_container_width=True, key="merge_none"):
                        _set_sel(lambda it, v: False)

                else:
                    _cur = []
                _picked = [it for k, it in enumerate(_items) if _cur[k]]
                _fill_list = _fills if _do_fill else []
                if _picked or _fill_list or _pair_pick:
                    _snap = list(_db)
                    st.download_button(
                        "⬇️ 合併前先下載目前資料備份（含照片，JSON）",
                        lambda: json.dumps(_snap, ensure_ascii=False, default=str).encode("utf-8"),
                        f"equipment_db_backup_{datetime.now().strftime('%Y%m%d_%H%M')}.json",
                        "application/json", use_container_width=True, key="merge_backup_dl")
                    _pn_items = sum(1 for it in _picked if it["kind"] == "new")
                    _pw = sum(1 for p_ in _pair_pick if p_["kind"] == "pair_web")
                    _px = sum(1 for p_ in _pair_pick if p_["kind"] == "pair")
                    _pnone = sum(1 for p_ in _pair_pick if p_["kind"] == "new")
                    _pn = _pn_items + _pnone
                    _pair_txt = (f"對應 {_pw + _px} 台（以網頁 {_pw}、以 Excel {_px}）" if _pw + _px else "對應 0 台")
                    if st.button(f"✅ 合併：新增 {_pn} 台、{_pair_txt}、更新 {len(_picked) - _pn_items} 台、"
                                 f"補填 {len(_fill_list)} 台",
                                 type="primary", use_container_width=True, key="merge_apply"):
                        n_add, n_upd, n_fil, n_par = apply_excel_merge(st.session_state["db"], _xl,
                                                                       _picked + _pair_pick, _fill_list)
                        save_json(st.session_state["db"])
                        log_activity("Excel 合併匯入", f"{_mg_up.name}：新增 {n_add} 台、{_pair_txt}、更新 {n_upd} 台、"
                                     f"補填 {n_fil} 台，目前共 {len(st.session_state['db'])} 台")
                        _flash = (f"✅ 已合併：新增 {n_add} 台、{_pair_txt}、更新 {n_upd} 台、補填 {n_fil} 台，"
                                  f"目前共 {len(st.session_state['db'])} 台。目前只存在這台伺服器，請到同步頁按「上傳到 Supabase」存到雲端。")
                        if any(p_["kind"] == "pair" and _has_real_code(_xl[p_["xl"]])
                               and _mnorm(_xl[p_["xl"]].get("設備編號")) != _mnorm(_db[p_["db"]].get("設備編號"))
                               for p_ in _pair_pick):
                            _flash += "（有改編號的設備，上傳時會用新檔名重傳照片，會比平常久一些）"
                        st.session_state["merge_flash"] = _flash
                        st.session_state["merge_parse"] = None; st.session_state["merge_sel"] = None
                        st.session_state["merge_up_ver"] = st.session_state.get("merge_up_ver", 0) + 1
                        st.rerun()
                elif not _items and not _fills and not _pairs:
                    st.success("✅ Excel 與網頁資料相同，沒有需要新增、更新或補填的設備。")
                else:
                    st.info("目前沒有勾選任何要合併的項目。")

                if _web_only:
                    with st.expander(f"⚫ 網頁有、Excel 沒有的設備（{len(_web_only)} 台，不會刪除）"):
                        st.dataframe(pd.DataFrame([{
                            "系統別": _db[i].get("系統別"),
                            "設備名稱": " ".join(str(_db[i].get("設備名稱") or "").split()),
                            "設備編號": _db[i].get("設備編號"),
                            "部門": _db[i].get("設備部門"),
                            "棟別／樓層": f"{_db[i].get('所在棟別') or ''} {_db[i].get('所在樓層') or ''}".strip(),
                        } for i in _web_only]), hide_index=True, use_container_width=True)

    # ── v3.8：重大能源使用設備評估表：原始檔與合併回 Excel（網頁 → Excel）──
    st.divider()
    st.markdown("#### 📁 重大能源使用設備評估表：原始檔與合併回 Excel")
    st.caption("原始評估表原封不動保存在雲端，管理員可下載與上傳時完全相同的檔案；「合併回 Excel」以原始檔為底，"
               "只把網頁上更新過的設備欄位寫進表4 對應儲存格，網頁新增的設備與修改明細另放在最後一張「網頁更新紀錄」工作表，"
               "其他工作表、格式、公式、圖表、外部連結全部保留。")
    if _sf_msg := st.session_state.pop("seu_flash", None):
        st.success(_sf_msg)
    _seu_files = st.session_state.setdefault("seu_files", seu_files_load())
    if st.session_state["edit_mode"]:
        _su = st.file_uploader("上傳評估表原始檔（.xlsx）", type=["xlsx"], key=f"seu_up_{st.session_state.get('seu_up_ver', 0)}")
        if _su is not None:
            _sb_ = _su.getvalue()
            if any(f_.get("md5") == hashlib.md5(_sb_).hexdigest() for f_ in _seu_files):
                st.caption("這份檔案已經保存過了。")
            elif st.button("💾 保存為評估表原始檔", type="primary", key="seu_save_go"):
                _sm, _se = enb_store_file(_sb_, _su.name, prefix="seu_")
                if _se:
                    st.error(f"❌ {_se}")
                else:
                    _seu_files.append(_sm); seu_files_save(_seu_files)
                    log_activity("評估表原始檔保存", f"{_su.name}（{_sm['size'] / 1024:,.0f} KB）")
                    st.session_state["seu_flash"] = f"✅ 已保存評估表原始檔：{_su.name}"
                    st.session_state["seu_up_ver"] = st.session_state.get("seu_up_ver", 0) + 1
                    st.rerun()
    if not _seu_files:
        st.info("尚未保存評估表原始檔。可在上方「Excel 合併匯入」上傳後按「💾 同時保存為評估表原始檔」，或在修改模式直接上傳。")
    else:
        with st.expander(f"🗂️ 原始檔版本（{len(_seu_files)} 份，最新在上）", expanded=False):
            for _i, _m in enumerate(reversed(_seu_files)):
                _c1, _c2 = st.columns([3, 2], vertical_alignment="center")
                _c1.markdown(f"**{_m['name']}**" + ("　🆕 最新" if _i == 0 else "")
                             + f"<br><span style='font-size:0.85em;color:#64748b'>上傳於 {_m['uploaded_at']}｜{_m['size'] / 1024:,.0f} KB｜"
                               f"MD5 {_m['md5']}｜{'☁️ 雲端' if _m.get('where') == 'cloud' else '💾 本機'}</span>", unsafe_allow_html=True)
                with _c2:
                    _enb_download_button(_m, f"seu_{_m['key']}")
                    if _ver_delete_ui(_m, _i == 0, _seu_files, lambda: seu_files_save(_seu_files), "評估表", f"seu_{_m['key']}"):
                        st.session_state["seu_flash"] = f"🗑️ 已刪除 {_m['uploaded_at']} 上傳的「{_m['name']}」"
                        st.session_state.pop("seu_plan", None)
                        st.session_state.pop("seu_out", None)
                        st.rerun()
        st.markdown("**📝 網頁資料合併回 Excel**")
        _base = st.selectbox("底稿（原始評估表版本）", list(reversed(_seu_files)),
                             format_func=lambda m: f"{m['name']}（{m['uploaded_at']}）", key="seu_base")
        if st.button("🔄 比對網頁與 Excel", use_container_width=True, key="seu_cmp_go"):
            _raw, _rerr = _enb_get_raw(_base)
            if _rerr:
                st.error(f"❌ {_rerr}")
            else:
                with st.spinner("比對中…"):
                    st.session_state["seu_plan"] = {"key": _base["key"], "plan": seu_build_plan(_raw, st.session_state["db"])}
                st.session_state.pop("seu_out", None)
        _sp = st.session_state.get("seu_plan")
        if _sp and _sp["key"] == _base["key"]:
            _pl = _sp["plan"]
            _upd = [k for k, d in enumerate(_pl["devices"]) if d["kind"] == "update"]
            _par = [k for k, d in enumerate(_pl["devices"]) if d["kind"] == "pair"]
            _q1, _q2, _q3, _q4, _q5 = st.columns(5)
            _q1.metric("⚪ 相同", f"{_pl['same']} 台")
            _q2.metric("🟡 網頁有更新", f"{len(_upd)} 台")
            _q3.metric("🟣 編號／位置不同", f"{len(_par)} 台")
            _q4.metric("🟢 網頁新增", f"{len(_pl['new'])} 台")
            _q5.metric("⚫ Excel 才有", f"{len(_pl['excel_only'])} 台")
            _rows = []
            for k, d in enumerate(_pl["devices"]):
                _rows.append({"寫回": True, "類別": "🟡 網頁有更新" if d["kind"] == "update" else "🟣 編號／位置不同",
                              "系統": d["sys"], "設備": d["name"], "編號（網頁）": d["code"], "工作表／列": f"{d['sheet'][:4]} 第 {d['row']} 列",
                              "修改內容": "；".join(f"{_MERGE_LABEL.get(f, f)} {ov or '（空白）'} → {nv:g}" if isinstance(nv, float)
                                                  else f"{_MERGE_LABEL.get(f, f)} {ov or '（空白）'} → ={nv['f']}" if isinstance(nv, dict)
                                                  else f"{_MERGE_LABEL.get(f, f)} {ov or '（空白）'} → {nv}" for f, _c, ov, nv in d["writes"])})
            if _rows:
                st.caption("取消勾選的設備不會寫回；公式儲存格（例如自動計算的欄位）一律不覆蓋，會列在紀錄表第③段。")
                _ed = st.data_editor(pd.DataFrame(_rows), hide_index=True, use_container_width=True, key=f"seu_ed_{_base['key']}",
                                     disabled=[c for c in _rows[0] if c != "寫回"],
                                     column_config={"寫回": st.column_config.CheckboxColumn("寫回", width="small"),
                                                    "修改內容": st.column_config.TextColumn("修改內容", width="large")})
                _picked = [k for k, v in enumerate(_ed["寫回"].tolist()) if v]
            else:
                st.success("✅ 表4 裡的設備和網頁一致，沒有要寫回的儲存格。")
                _picked = []
            if _pl["new"]:
                with st.expander(f"🟢 網頁新增的 {len(_pl['new'])} 台（寫進「網頁更新紀錄」第①段）"):
                    st.dataframe(pd.DataFrame([{"系統": n.get("系統別"), "設備": " ".join(str(n.get("設備名稱") or "").split()),
                                                "編號": n.get("設備編號"), "部門": n.get("設備部門"),
                                                "棟別／樓層": f"{n.get('所在棟別') or ''} {n.get('所在樓層') or ''}".strip()}
                                               for n in _pl["new"]]), hide_index=True, use_container_width=True)
            if _pl["excel_only"]:
                with st.expander(f"⚫ Excel 才有的 {len(_pl['excel_only'])} 台（保留不動）"):
                    st.dataframe(pd.DataFrame(_pl["excel_only"], columns=["系統", "設備", "編號"]), hide_index=True, use_container_width=True)
            if st.button(f"📝 產生更新後 Excel（寫回 {len(_picked)} 台＋網頁更新紀錄）", type="primary",
                         use_container_width=True, key="seu_build_go"):
                _raw, _rerr = _enb_get_raw(_base)
                if _rerr:
                    st.error(f"❌ {_rerr}")
                else:
                    with st.spinner("產生並檢查中…"):
                        _nb, _done, _skip, _berr = seu_build_xlsx(_raw, _pl, _picked, _base["name"])
                        _dc = {}
                        if not _berr:
                            _dset = {x[:4] for x in _done}
                            for k in _picked:
                                d = _pl["devices"][k]
                                for f, c, ov, nv in d["writes"]:
                                    if (d["sys"], d["name"], d["code"], f) in _dset:
                                        _dc[(d["sheet"], d["row"], c)] = nv
                            _verr = seu_verify_xlsx(_raw, _nb, _dc)
                    if _berr:
                        st.error(f"❌ {_berr}")
                    elif _verr:
                        st.error("❌ 自動檢查沒有通過，為避免產生錯誤的評估表，這次不提供下載：\n\n" + "\n".join(f"- {e}" for e in _verr[:10]))
                    else:
                        _stem = re.sub(r"\.xlsx$", "", _base["name"], flags=re.I)
                        st.session_state["seu_out"] = {"key": _base["key"], "bytes": _nb,
                                                       "name": f"{_stem}_網頁更新_{datetime.now().strftime('%Y%m%d')}.xlsx",
                                                       "done": len(_done), "skip": len(_skip)}
                        log_activity("評估表合併回 Excel", f"底稿 {_base['name']}：寫入 {len(_done)} 格、公式欄略過 {len(_skip)} 格、"
                                     f"網頁新增 {len(_pl['new'])} 台")
            _so = st.session_state.get("seu_out")
            if _so and _so["key"] == _base["key"]:
                st.success(f"✅ 已產生並通過檢查：寫入 {_so['done']} 格"
                           + (f"、公式欄略過 {_so['skip']} 格" if _so["skip"] else "") + "。開啟時 Excel 會自動重新計算評分。")
                st.download_button(f"⬇️ 下載 {_so['name']}", _so["bytes"], file_name=_so["name"],
                                   mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                   use_container_width=True, key="seu_out_dl")

    st.divider()
    st.markdown("#### 🔁 整批覆蓋（原功能）")
    st.warning("⚠️ 此操作將覆蓋所有已修改的設備資料與照片，請謹慎！")

    if not os.path.exists(EXCEL_FILE):
        st.warning(f"⚠️ 未偵測到 Excel 檔案（雲端環境），目前使用內建示範資料。")
        if st.session_state["edit_mode"]:
            if st.button("🔄 載入內建示範資料", type="primary"):
                st.session_state["db"] = get_builtin_data()
                st.session_state["data_source"] = "builtin"; st.session_state["synced_sigs"] = None
                _draw_sidebar_status()
                save_json(st.session_state["db"])
                log_activity("重新載入設備資料", f"載入內建示範資料，共 {len(st.session_state['db'])} 筆")
                st.success(f"✅ 已載入內建資料！共 {len(st.session_state['db'])} 筆。")
                st.rerun()
        else:
            st.info("請切換至「✏️ 修改模式」才能執行重新載入。")
    else:
        st.success(f"✅ 找到 Excel 檔案：{EXCEL_FILE}")
        if st.session_state["edit_mode"]:
            if st.button("🔄 確認重新載入 Excel", type="primary"):
                st.session_state["db"] = init_from_excel()
                st.session_state["data_source"] = "excel"; st.session_state["synced_sigs"] = None
                _draw_sidebar_status()
                save_json(st.session_state["db"])
                log_activity("重新載入設備資料", f"從 Excel 重新載入，共 {len(st.session_state['db'])} 筆")
                st.success(f"✅ 已重新載入！共 {len(st.session_state['db'])} 筆。")
                st.rerun()
        else:
            st.info("請切換至「✏️ 修改模式」才能執行重新載入。")

    st.divider()
    st.markdown(f"目前資料庫共 **{len(st.session_state['db'])}** 筆設備")
    st.markdown(f"本地存檔：`{DB_JSON}`（{'✅ 已存在' if os.path.exists(DB_JSON) else '⚠️ 尚未建立'}）")

    st.divider()
    st.subheader("🔋 能源基線追蹤表（EnB）")
    st.info("v3.8 起，能源基線追蹤資料改由「🔒 能源基線資料管理」頁上傳整份「各項能源基線追蹤表」Excel 更新（支援多年度、"
            "保存原始檔供管理員下載），並自動同步雲端，這裡不再提供單表同步。")

    st.divider()
    st.subheader("☁️ Supabase 雲端同步")
    _sb_client = get_supabase_client()
    if not _sb_client:
        st.info(
            "尚未偵測到 Supabase 連線設定。請確認 Streamlit Secrets 裡已設定 "
            "`SUPABASE_URL` 與 `SUPABASE_SERVICE_KEY`（設定完通常幾秒內就會生效，"
            "不需要重新部署）。"
        )
    else:
        st.success("✅ 已連線到 Supabase。")
        st.caption(
            "「上傳」是把目前畫面上看到的資料（含照片）整批寫進 Supabase，覆蓋雲端原本的內容（照片只傳有變動的，沒變的略過）；"
            "「下載」是把 Supabase 裡的資料整批抓回來，覆蓋目前畫面上的內容。"
            "建議規則：**做完一批編輯後上傳一次**；**重新部署或懷疑本地資料被清空時下載一次**。"
            "系統重新啟動、找不到本地存檔時，也會自動嘗試從 Supabase 下載一次。"
        )
        if not st.session_state["edit_mode"]:
            st.info("請切換至「✏️ 修改模式」才能執行同步。")
        else:
            st.markdown("**設備盤查資料（含照片）**")
            c1, c2 = st.columns(2)
            with c1:
                _offline = bool(st.session_state.get("cloud_offline"))
                _ok_push = True
                if _offline:
                    st.warning("目前畫面是「雲端連不上」時載入的內建資料，上傳會把雲端覆蓋成這份舊資料。")
                    _ok_push = st.checkbox("我確認目前畫面的資料是最新的，仍要上傳", key="sb_push_force")
                def _do_push(pre=None):
                    """實際上傳；pre 是上傳前比對結果，用來在成功訊息前加一行比對摘要"""
                    _pb = st.progress(0.0, text="準備上傳…")
                    def _push_cb(stage, done, total):
                        # 階段只有一步（total 為 1）時只顯示階段名稱；上傳照片時顯示「已處理 / 總數」
                        _pb.progress(min(max((done / total) if total else 1.0, 0.0), 1.0),
                                     text=stage + (f"：{done} / {total}" if total > 1 else ""))
                    ok, msg = push_equipment_to_supabase(
                        st.session_state["db"], force=bool(st.session_state.get("sb_push_force_photos")), progress=_push_cb)
                    _pb.empty()
                    if ok:
                        _vline = next((ln for ln in msg.splitlines() if "雲端已確認" in ln), "")
                        log_activity("Supabase上傳", f"設備資料：{msg.splitlines()[0]}" + ("（有照片上傳失敗）" if "⚠️ 有" in msg else "")
                                     + (f"；{_vline.replace('⚠️ ', '')}" if _vline else ""))
                        st.session_state["data_source"] = "cloud"                      # 上傳成功 → 雲端與目前畫面一致
                        st.session_state["synced_sigs"] = _sync_sigs(st.session_state["db"])
                        # v3.7：更新雲端版本號，並把這份資料寫成本地存檔（與雲端同一版、沒有未上傳修改）
                        _nv = _new_equip_version()
                        _v_ok, _v_err = set_cloud_equip_version(_nv)
                        # 畫面上的照片沒有全部載入時（雲端照片已保留），本地存檔缺照片 → 不標記為雲端同一版，
                        # 下一個開網頁的人會重新從雲端下載完整資料
                        _ph_full = (not pre) or all(pre["loaded"][k] >= pre["after"][k] for k in pre["loaded"])
                        save_json(st.session_state["db"], mark_dirty=False)
                        save_equip_meta(_nv if (_v_ok and _ph_full) else None)
                        st.session_state["cloud_version"] = _nv if _v_ok else None
                        st.session_state.pop("local_dirty_pending", None)
                        if not _v_ok:
                            st.warning("⚠️ 資料已上傳，但雲端版本號沒寫入成功：其他人下次開網頁會多下載一次，不影響資料。"
                                       f"（{_v_err}）")
                        elif not _ph_full:
                            st.caption("ℹ️ 目前畫面的照片沒有全部載入（雲端照片都已保留），下一個開網頁的人會重新從雲端下載完整照片。")
                        _draw_sidebar_status()
                        st.session_state.pop("cloud_offline", None)
                        if pre:
                            _c, _a = pre["cloud"], pre["after"]
                            _pc = sum(_c[k] for k in _c if k != "設備"); _pa = sum(_a[k] for k in _a if k != "設備")
                            st.caption(f"上傳前比對：設備 {_c['設備']} → {_a['設備']} 台；照片 {_pc} → {_pa} 張"
                                       + ("（數量減少，已由您確認）" if pre["drops"] else "（沒有減少）"))
                        (st.warning if "⚠️" in msg else st.success)(f"{'⚠️' if '⚠️' in msg else '✅'} {msg}" if "⚠️" not in msg else msg)
                    else:
                        st.error(f"❌ {msg}")

                # 上傳前比對（v3.7）：照片或設備數「上傳後會比雲端少」時先攔下，勾選確認才能上傳；
                # 沒有減少就直接上傳；雲端查不到（連線異常）就不上傳。
                _db_sig = hashlib.md5(repr(sorted(_sync_sigs(st.session_state["db"]).items())).encode()).hexdigest()
                _pre = st.session_state.get("push_pre")
                if _pre and _pre.get("sig") != _db_sig:                 # 比對後資料又改過 → 比對結果作廢
                    st.session_state.pop("push_pre", None); _pre = None
                if st.button("⬆️ 上傳設備資料到 Supabase", use_container_width=True, key="sb_push_equip",
                             disabled=not _ok_push):
                    st.session_state.pop("push_pre", None); _pre = None
                    with st.spinner("上傳前比對雲端的設備與照片數…"):
                        _res, _perr = precheck_push_equipment(st.session_state["db"])
                    if _perr:
                        st.error(f"❌ 雲端連線異常，無法比對照片數，這次先不上傳，請稍後再試。（{_perr}）")
                    elif _res["drops"]:
                        st.session_state["push_pre"] = dict(_res, sig=_db_sig)
                        st.rerun()
                    else:
                        _do_push(_res)
                if _pre:
                    _c, _a, _l = _pre["cloud"], _pre["after"], _pre["loaded"]
                    _rows = []
                    for k in ("設備", "外觀照片", "銘牌照片", "銘牌照片2"):
                        _d = _a[k] - _c[k]
                        _rows.append({"項目": k, "雲端現況": str(_c[k]), "上傳後": str(_a[k]),
                                      "差異": f"{_d:+d}" if _d else "0",
                                      "目前畫面已載入": "—" if k == "設備" else str(_l[k])})
                    _lost_ph = sum(v for k, v in _pre["drops"].items() if k != "設備")
                    _less = "、".join(x for x in ((f"{_pre['drops']['設備']} 台設備" if "設備" in _pre["drops"] else ""),
                                                   (f"{_lost_ph} 張照片" if _lost_ph else "")) if x)
                    st.error(f"⛔ 已暫停上傳：上傳後雲端會比現在少 {_less}"
                             + "。可能是連線異常時資料沒下載完整，或目前畫面是內建／舊資料；"
                               "建議先按「⬇️ 從 Supabase 下載設備資料」或「從 Storage 依檔名補回照片」。")
                    st.dataframe(pd.DataFrame(_rows), hide_index=True, use_container_width=True)
                    if _pre["gone"]:
                        with st.expander(f"展開看會消失的 {len(_pre['gone'])} 台設備（雲端有、目前畫面沒有）"):
                            st.dataframe(pd.DataFrame([{"設備編號": g[0], "設備名稱": g[1],
                                                        "雲端照片": "、".join(g[2]) or "—"} for g in _pre["gone"]]),
                                         hide_index=True, use_container_width=True)
                    _pre_ok = st.checkbox("我確認減少的設備或照片是刻意刪除的", key="push_pre_ok")
                    _pc1, _pc2 = st.columns([2, 1])
                    if _pc1.button("仍要上傳", type="primary", use_container_width=True, key="push_pre_go",
                                   disabled=not _pre_ok):
                        st.session_state.pop("push_pre", None)
                        st.session_state.pop("push_pre_ok", None)
                        _do_push(_pre)
                    if _pc2.button("取消", use_container_width=True, key="push_pre_cancel"):
                        st.session_state.pop("push_pre", None)
                        st.session_state.pop("push_pre_ok", None)
                        st.rerun()
                # 平常只傳有變動的照片；懷疑雲端照片有問題（或想全部重新確認一遍）時勾這個，全部重傳
                st.checkbox("強制重傳所有照片（平常不用勾；懷疑雲端照片有問題時才勾）", key="sb_push_force_photos")
            with c2:
                if st.button("⬇️ 從 Supabase 下載設備資料", use_container_width=True, key="sb_pull_equip"):
                    with st.spinner("下載中，含照片可能需要一點時間…"):
                        _dl_v, _ = get_cloud_equip_version()      # 先取版本號再下載：下載期間若有人上傳，下次開網頁會再核對到新版
                        data, err = pull_equipment_from_supabase()
                    if err:
                        st.error(f"❌ {err}")
                    else:
                        st.session_state["db"] = data
                        st.session_state.pop("cloud_offline", None)   # 已成功從雲端取得資料，解除「雲端連不上」狀態
                        st.session_state["data_source"] = "cloud"
                        st.session_state["synced_sigs"] = _sync_sigs(data)
                        st.session_state["cloud_verify"] = None
                        st.session_state["cloud_version"] = _dl_v
                        st.session_state.pop("local_dirty_pending", None)
                        _draw_sidebar_status()
                        save_json(data, mark_dirty=False)
                        save_equip_meta(_dl_v if _photos_complete() else None)
                        log_activity("Supabase下載", f"設備資料：共 {len(data)} 筆")
                        st.success(f"✅ 已下載 {len(data)} 筆設備資料！")
                        st.rerun()

            if st.button("🖼️ 從 Storage 依檔名補回照片（只補缺的，不覆蓋既有照片）",
                         use_container_width=True, key="sb_restore_photos"):
                with st.spinner("掃描 Storage 並下載照片中，請稍候…"):
                    _cnt, _msg = restore_photos_from_storage(st.session_state["db"])
                if _cnt is None:
                    st.error(f"❌ {_msg}")
                else:
                    save_json(st.session_state["db"], mark_dirty=False)   # 補回的是雲端既有照片，不算未上傳的修改
                    _total = sum(_cnt.values())
                    log_activity("Supabase補回照片", f"{_msg}；補回 {_total} 張")
                    st.success(f"✅ {_msg}；共補回 {_total} 張"
                               f"（外觀 {_cnt['外觀照片']}、銘牌 {_cnt['銘牌照片']}、銘牌2 {_cnt['銘牌照片2']}）")

            st.caption("能源基線追蹤資料（多年度）在「🔒 能源基線資料管理」上傳 Excel 或網頁編輯時就會自動同步雲端，不需另外上傳下載。")


    st.error(
        "**重要：**equipment_db.json（含所有網頁上傳的照片）只存在於目前這台伺服器的本地硬碟，"
        "不在 GitHub repo 裡。**只要更新 app.py、重新部署，這個檔案就會被清空**，"
        "回到 Excel 或內建示範資料的狀態。任何時候要更新程式碼之前，請先在這裡「匯出備份」，"
        "部署完成後再回來「還原備份」，才不會遺失網頁上傳的照片與手動編輯的內容。"
    )
    bcol1, bcol2 = st.columns(2)
    with bcol1:
        st.markdown("**匯出備份**")
        backup_bytes = json.dumps(st.session_state["db"], ensure_ascii=False, default=str).encode("utf-8")
        n_photo = sum(1 for r in st.session_state["db"] if r.get("外觀照片") or r.get("銘牌照片") or r.get("銘牌照片2"))
        st.caption(f"目前共 {len(st.session_state['db'])} 筆設備，其中 {n_photo} 筆含照片。")
        st.download_button(
            "⬇️ 匯出設備資料庫備份（含照片，JSON）",
            backup_bytes,
            f"equipment_db_backup_{datetime.now().strftime('%Y%m%d_%H%M')}.json",
            "application/json",
            use_container_width=True,
        )
    with bcol2:
        st.markdown("**還原備份**")
        if not st.session_state["edit_mode"]:
            st.info("請切換至「✏️ 修改模式」才能還原備份。")
        else:
            up_backup = st.file_uploader("選擇之前匯出的備份 JSON 檔", type=["json"], key="restore_backup_uploader")
            if up_backup is not None:
                try:
                    restored = json.loads(up_backup.read().decode("utf-8"))
                    if not isinstance(restored, list):
                        st.error("❌ 檔案格式不正確：預期是一份設備清單（JSON 陣列）。")
                    else:
                        r_photo = sum(1 for r in restored if isinstance(r, dict) and (r.get("外觀照片") or r.get("銘牌照片") or r.get("銘牌照片2")))
                        st.warning(f"⚠️ 偵測到備份檔含 {len(restored)} 筆設備，其中 {r_photo} 筆含照片。"
                                   f"還原後將**覆蓋目前的 {len(st.session_state['db'])} 筆資料**，此操作無法復原。")
                        if st.button("✅ 確認還原（覆蓋目前資料）", type="primary", use_container_width=True):
                            st.session_state["db"] = restored
                            st.session_state["data_source"] = "backup"; st.session_state["synced_sigs"] = None
                            save_json(st.session_state["db"])
                            log_activity("還原設備資料庫備份", f"還原 {len(restored)} 筆設備（{r_photo} 筆含照片）")
                            st.success("✅ 已還原！")
                            st.rerun()
                except Exception as e:
                    st.error(f"❌ 無法解析備份檔：{e}")

    st.divider()
    st.subheader("🗜️ 批次壓縮既有照片")
    st.caption(
        f"新上傳的照片現在會自動壓縮（長邊限制 {PHOTO_MAX_DIM}px、JPEG 品質 {PHOTO_QUALITY}），"
        "但資料庫裡舊的、還沒套用這個規則的大尺寸照片不會自動變小。點下面的按鈕可以一次全部重新壓縮。"
    )
    if not st.session_state["edit_mode"]:
        st.info("請切換至「✏️ 修改模式」才能執行批次壓縮。")
    else:
        total_kb = sum(
            len(base64.b64decode(rec[k])) / 1024
            for rec in st.session_state["db"] for k in ("外觀照片", "銘牌照片", "銘牌照片2") if rec.get(k)
        )
        n_photos = sum(1 for rec in st.session_state["db"] for k in ("外觀照片", "銘牌照片", "銘牌照片2") if rec.get(k))
        st.markdown(f"目前資料庫共 **{n_photos}** 張照片，總大小約 **{total_kb/1024:,.1f} MB**。")
        if st.button("🗜️ 壓縮資料庫中所有照片", use_container_width=True):
            total_before = total_after = 0.0
            n_changed = 0
            with st.spinner("壓縮中，請稍候…"):
                for rec in st.session_state["db"]:
                    for key in ("外觀照片", "銘牌照片", "銘牌照片2"):
                        b64 = rec.get(key)
                        if not b64:
                            continue
                        raw = base64.b64decode(b64)
                        before_kb = len(raw) / 1024
                        compressed = compress_photo_bytes(raw)
                        after_kb = len(compressed) / 1024
                        total_before += before_kb
                        total_after += after_kb
                        if after_kb < before_kb * 0.95:   # 已經很小的圖就不重複處理
                            rec[key] = base64.b64encode(compressed).decode()
                            n_changed += 1
                save_json(st.session_state["db"])
            log_activity("批次壓縮照片",
                         f"處理 {n_changed} 張，總大小 {total_before/1024:.1f}MB → {total_after/1024:.1f}MB")
            st.success(f"✅ 完成！共重新壓縮 {n_changed} 張照片，"
                       f"總大小從 {total_before/1024:,.1f}MB 降到 {total_after/1024:,.1f}MB。")
            st.rerun()

    st.divider()
    st.subheader("📜 操作日誌")
    st.caption(
        "記錄登入、設備新增／編輯／刪除、Excel 重新載入與 EnB 同步等關鍵操作，"
        "方便事後追查是誰在什麼時候改了什麼（目前系統共用一組管理員密碼，"
        "操作者暫時只會顯示「管理員」；日後若改成個人帳密登入，可再擴充成記錄實際使用者）。"
    )
    logs = load_activity_log()
    if not logs:
        st.info("目前沒有任何操作紀錄。")
    else:
        max_n = len(logs)
        if max_n <= 5:
            n_show = max_n
        else:
            n_show = st.slider("顯示最近幾筆", 5, min(200, max_n), min(20, max_n))
        df_log = pd.DataFrame(logs[-n_show:][::-1])
        df_log.columns = ["時間", "動作", "詳細內容"]
        centered_table(df_log, context="log")
        st.download_button(
            "⬇️ 下載完整操作日誌 CSV",
            pd.DataFrame(logs).to_csv(index=False).encode("utf-8-sig"),
            "activity_log.csv", "text/csv"
        )


# ─────────────────────────────────────────────────────────────────────────────
# ── 頁面：版面格式設定（僅管理員可見）
# ─────────────────────────────────────────────────────────────────────────────
elif "版面格式" in menu:
    if not st.session_state["logged_in"]:
        st.warning("請先登入管理員帳號")
        st.stop()

    st.subheader("🎨 版面格式設定")
    st.info("調整後即時套用至全站，並自動儲存，重新整理或重新部署後仍會保留。")

    fmt = st.session_state["fmt"]

    # ── 頂部標題橫幅（套用所有分頁）：按「儲存」才生效；預覽依輸入框即時更新
    with st.expander("🏷️ 公司與系統資訊（顯示在側邊欄，套用所有分頁）", expanded=True):
        if _hm := st.session_state.pop("hdr_flash", None):
            st.success(_hm)
        _hcur = _hdr_texts(fmt)
        _hlab = {"hdr_company": "公司名稱", "hdr_system": "系統名稱", "hdr_info": "資訊列"}
        _hin = {k: (st.text_area(_hlab[k] + "（每按一次 Enter 換一行）", value=_hcur[k], key=f"w_{k}", height=90)
                    if k == "hdr_info" else st.text_input(_hlab[k], value=_hcur[k], key=f"w_{k}"))
                for k in _HDR_DEFAULTS}
        st.caption("預覽（顯示在側邊欄標題下方；「ℹ️ 系統資訊」可點開）")
        st.markdown(f"<div style='background:#1a3a5c;border-radius:10px;padding:10px 14px;max-width:320px'>"
                    f"{_sidebar_info_html(_hdr_texts(_hin))}</div>", unsafe_allow_html=True)
        st.caption("資訊列只是文字；儀表板「廠區樓地板面積」的數字不會跟著改。")
        _hc1, _hc2, _ = st.columns([1, 1, 3])
        if _hc1.button("💾 儲存", key="hdr_save", type="primary", use_container_width=True):
            for k, v in _hin.items():
                v = v.strip()
                if v and v != _HDR_DEFAULTS[k]:
                    fmt[k] = v
                else:
                    fmt.pop(k, None)
                st.session_state.pop(f"w_{k}", None)
            save_layout(fmt)
            log_activity("編輯頂部標題橫幅", "；".join(f"{_hlab[k]}：{fmt.get(k, '（預設）')}" for k in _hlab))
            st.session_state["hdr_flash"] = "✅ 已儲存，側邊欄的公司與系統資訊已更新"
            st.rerun()
        if _hc2.button("↺ 恢復預設", key="hdr_reset", use_container_width=True):
            for k in _HDR_DEFAULTS:
                fmt.pop(k, None)
                st.session_state.pop(f"w_{k}", None)
            save_layout(fmt)
            log_activity("編輯頂部標題橫幅", "恢復預設文字")
            st.session_state["hdr_flash"] = "✅ 已恢復預設文字"
            st.rerun()

    FONTS = [
        "Noto Sans TC",
        "Microsoft JhengHei",
        "Arial",
        "Georgia",
        "Courier New",
        "Times New Roman",
    ]

    # ── 全域設定
    with st.expander("🌐 全域字型設定", expanded=True):
        col1, col2 = st.columns(2)
        with col1:
            ff = st.selectbox("全站字型", FONTS,
                              index=FONTS.index(fmt.get("font_family","Noto Sans TC"))
                              if fmt.get("font_family","Noto Sans TC") in FONTS else 0)
            fmt["font_family"] = ff
        with col2:
            st.markdown(f"""
<div style='font-family:{ff};font-size:16px;padding:12px;
            background:#f8fafc;border-radius:8px;margin-top:22px'>
  預覽：永寬化學 ISO 50001 管理系統<br>
  <span style='font-size:13px;color:#64748b'>ABCDE abcde 12345</span>
</div>""", unsafe_allow_html=True)

    # ── 各頁面設定 tabs
    t1, t2, t3, t4, t5, t6 = st.tabs([
        "📊 儀表板", "🗂️ 設備盤查", "📐 評分標準", "⚡ 能源換算", "📈 負載分析", "🔋 能源基線追蹤"
    ])

    with t1:
        st.markdown("#### 儀表板頁面")
        st.caption("標題：KPI數字／提示框數字／圖表標題　｜　圖片字體：圖例、座標軸、數據標籤　｜　表格：表格字體")
        c1, c2, c3 = st.columns(3)
        with c1:
            fmt["dash_title_size"] = st.slider(
                "標題", 10, 48, fmt.get("dash_title_size", 28), 1, key="dts_title")
        with c2:
            fmt["dash_chart_font_size"] = st.slider(
                "圖片字體", 8, 24, fmt.get("dash_chart_font_size", 13), 1, key="dts_chart")
        with c3:
            fmt["dash_table_size"] = st.slider(
                "表格字體", 10, 36, fmt.get("dash_table_size", 14), 1, key="dts")
        fmt["dash_table_align"] = "center" if st.radio(
            "表格對齊", ["置中","靠左"], index=0 if fmt.get("dash_table_align","center")=="center" else 1,
            horizontal=True, key="dta") == "置中" else "left"

        # Preview
        st.markdown("---")
        st.markdown("**預覽效果**")
        preview_df = pd.DataFrame({
            "系統別": ["製程系統","空調系統","照明系統"],
            "耗電量(kWh)": ["895,644","525,255","116,778"],
            "佔比(%)": ["52.0%","30.5%","6.8%"],
            "A級設備": ["16","2","0"],
        })
        centered_table(preview_df, context="dash")

    with t2:
        st.markdown("#### 設備盤查頁面")
        st.caption("標題：展開卡標題／摘要卡片數字／設備明細數字　｜　表格：設備資料表格字體（此頁無圖表）")
        c1, c2 = st.columns(2)
        with c1:
            fmt["equip_title_size"] = st.slider(
                "標題", 10, 36, fmt.get("equip_title_size", 14), 1, key="ets_title")
        with c2:
            fmt["equip_table_size"] = st.slider(
                "表格字體", 10, 36, fmt.get("equip_table_size", 14), 1, key="ets")
        fmt["equip_table_align"] = "center" if st.radio(
            "表格對齊", ["置中","靠左"],
            index=0 if fmt.get("equip_table_align","center")=="center" else 1,
            horizontal=True, key="ea") == "置中" else "left"

    with t3:
        st.markdown("#### 評分標準頁面")
        st.caption("標題：章節標題文字　｜　表格：評分表字體（此頁無圖表）")
        c1, c2 = st.columns(2)
        with c1:
            fmt["score_title_size"] = st.slider(
                "標題", 10, 36, fmt.get("score_title_size", 18), 1, key="sts_title")
        with c2:
            fmt["score_table_size"] = st.slider(
                "表格字體", 10, 36, fmt.get("score_table_size", 14), 1, key="sts")
        fmt["score_table_align"] = "center" if st.radio(
            "表格對齊", ["置中","靠左"],
            index=0 if fmt.get("score_table_align","center")=="center" else 1,
            horizontal=True, key="sta") == "置中" else "left"
        st.markdown("---")
        st.markdown("**預覽效果**")
        preview_score = pd.DataFrame({
            "耗能估比範圍": ["— ～ 0.24%","0.25% ～ 0.49%","0.50% ～ 0.74%","0.75% ～","1.00% ～"],
            "分數": [1,2,3,4,5],
        })
        centered_table(preview_score, context="score")

    with t4:
        st.markdown("#### 能源換算頁面")
        st.caption("標題：KPI數字／圖表標題　｜　圖片字體：圖例、數據標籤　｜　表格：換算表字體")
        c1, c2, c3 = st.columns(3)
        with c1:
            fmt["energy_title_size"] = st.slider(
                "標題", 10, 36, fmt.get("energy_title_size", 16), 1, key="ents_title")
        with c2:
            fmt["energy_chart_font_size"] = st.slider(
                "圖片字體", 8, 24, fmt.get("energy_chart_font_size", 13), 1, key="ents_chart")
        with c3:
            fmt["energy_table_size"] = st.slider(
                "表格字體", 10, 36, fmt.get("energy_table_size", 14), 1, key="ents")
        fmt["energy_table_align"] = "center" if st.radio(
            "表格對齊", ["置中","靠左"],
            index=0 if fmt.get("energy_table_align","center")=="center" else 1,
            horizontal=True, key="enta") == "置中" else "left"

    with t5:
        st.markdown("#### 每日負載分析頁面")
        st.caption("標題：KPI數字／圖表標題　｜　圖片字體：圖例、座標軸　｜　表格：負載曲線表字體")
        c1, c2, c3 = st.columns(3)
        with c1:
            fmt["load_title_size"] = st.slider(
                "標題", 10, 36, fmt.get("load_title_size", 16), 1, key="lts_title")
        with c2:
            fmt["load_chart_font_size"] = st.slider(
                "圖片字體", 8, 24, fmt.get("load_chart_font_size", 13), 1, key="lts_chart")
        with c3:
            fmt["load_table_size"] = st.slider(
                "表格字體", 10, 36, fmt.get("load_table_size", 14), 1, key="lts")
        fmt["load_table_align"] = "center" if st.radio(
            "表格對齊", ["置中","靠左"],
            index=0 if fmt.get("load_table_align","center")=="center" else 1,
            horizontal=True, key="lta") == "置中" else "left"

    with t6:
        st.markdown("#### 能源基線追蹤頁面")
        st.caption("套用到：能源基線追蹤-單位產量耗能／整廠用電量／重大設備 這三個頁面　｜　"
                    "標題：KPI數字／圖表標題　｜　圖片字體：圖例、座標軸　｜　表格：資料表字體")
        c1, c2, c3 = st.columns(3)
        with c1:
            fmt["enb_title_size"] = st.slider(
                "標題", 10, 36, fmt.get("enb_title_size", 16), 1, key="enbts_title")
        with c2:
            fmt["enb_chart_font_size"] = st.slider(
                "圖片字體", 8, 24, fmt.get("enb_chart_font_size", 13), 1, key="enbts_chart")
        with c3:
            fmt["enb_table_size"] = st.slider(
                "表格字體", 10, 36, fmt.get("enb_table_size", 14), 1, key="enbts")
        fmt["enb_table_align"] = "center" if st.radio(
            "表格對齊", ["置中","靠左"],
            index=0 if fmt.get("enb_table_align","center")=="center" else 1,
            horizontal=True, key="enbta") == "置中" else "left"

    st.session_state["fmt"] = fmt
    save_layout(fmt)

    # ── 儲存／重設按鈕
    st.divider()
    col_s, col_r, col_info = st.columns([1, 1, 3])
    with col_s:
        if st.button("💾 儲存設定", type="primary", use_container_width=True):
            save_layout(fmt)
            log_activity("儲存版面設定", "")
            st.success("✅ 已儲存！")
    with col_r:
        if st.button("🔄 恢復全部預設值", type="secondary", use_container_width=True):
            default_fmt = {
                "dash_title_size": 28, "dash_chart_font_size": 13,
                "dash_table_size": 14, "dash_table_align": "center",
                "equip_title_size": 14, "equip_table_size": 16, "equip_table_align": "center",
                "score_title_size": 18, "score_table_size": 14, "score_table_align": "center",
                "energy_title_size": 16, "energy_chart_font_size": 13,
                "energy_table_size": 14, "energy_table_align": "center",
                "load_title_size": 16, "load_chart_font_size": 13,
                "load_table_size": 14, "load_table_align": "center",
                "enb_title_size": 16, "enb_chart_font_size": 13,
                "enb_table_size": 14, "enb_table_align": "center",
                "font_family": "Noto Sans TC",
            }
            st.session_state["fmt"] = default_fmt
            save_layout(default_fmt)
            log_activity("恢復版面預設值", "")
            st.success("✅ 已恢復預設值！")
            st.rerun()
    with col_info:
        st.markdown("""
<div style='background:#f0fdf4;padding:10px 14px;border-radius:8px;
            border-left:4px solid #22c55e;font-size:13px;margin-top:4px'>
  💡 拖動滑桿當下就會自動存檔；「儲存設定」按鈕是額外提供明確的存檔確認，兩者效果相同。
</div>""", unsafe_allow_html=True)

    st.divider()
    with st.expander("🔍 除錯用：目前實際生效的設定值（如果調整滑桿沒有效果，把這裡展開後截圖給開發人員）"):
        st.caption(
            "這裡顯示的是系統目前實際記憶體中使用的完整設定值。"
            "如果你剛剛調整過某個滑桿、上面的數字卻沒有跟著變，代表設定沒有正確寫入，是真的問題；"
            "如果這裡的數字是對的，但畫面上看起來沒變，通常代表瀏覽器頁面需要重新整理，"
            "或者 GitHub 上傳的還不是最新版 app.py。"
        )
        st.json(st.session_state.get("fmt", {}))
        st.caption(f"版面設定存檔（layout_settings.json）是否存在：{os.path.exists(LAYOUT_JSON)}")
