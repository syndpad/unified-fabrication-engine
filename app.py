import os
import tempfile
from datetime import date

import ezdxf
import pandas as pd
import streamlit as st

from gafy_auth import get_secret, verify_token
from gafy_flooring import (FlooringConfig, export_flooring_shop_dxf,
                           extract_flooring, flooring_cutting_groups,
                           parse_material_map)
from unified_engine_core import UnifiedFabricationEngine
from gafy_format_outputs import (CuttingGroup, CuttingRow, DetailPiece, JobData,
                                 export_cutting_list_excel, export_detail_sheets_dxf,
                                 plan_detail_sheets_for_cutting_rows)

# Finished face marked by the thick line in the section detail
# (Phase 7). Front (exposed) is the default; any other face only when
# the user explicitly selects it here -- never guessed.
FINISH_FACE_OPTIONS = ["front", "back", "left", "right", "top", "bottom", "none"]

st.set_page_config(
    page_title="Gafy AI Engine | Unified Fabrication Platform",
    layout="wide",
    page_icon="⚙️",
)

LOGO_CANDIDATES = ["Gafy_Logo.png", "gafy_logo.png", "logo.png", "brand_logo.png", "logo.jpg", "logo.jpeg"]

FINISHES = ["Polished", "Honed", "Bush-hammered", "Brushed", "Sandblasted", "Semi-polished", "Other"]

T = {
    "en": {
        "locked_title": "🔒 Subscription required",
        "locked_body": "Gafy AI Engine is available to Offery subscribers. Open it from the link inside Offery; if your link expired, go back to Offery and open it again.",
        "locked_config": "The engine subscription gate is not configured yet (missing server secret). Contact the administrator.",
        "controls": "Job & Fabrication Controls",
        "project": "Project Name", "client": "Client", "date": "Date",
        "list_no": "Cutting List No.", "list_no_ph": "e.g. D-0001",
        "material_profile": "Material Profile",
        "material": "Material (marble / granite / stone type)",
        "material_ph": "e.g. Carrara Marble",
        "finish": "Finish", "finish_other": "Finish (specify)",
        "finish_face": "Finished face (thick line in section detail)",
        "face_front": "Front (exposed) — default", "face_back": "Back",
        "face_left": "Left edge", "face_right": "Right edge",
        "face_top": "Top edge", "face_bottom": "Bottom edge",
        "face_none": "None (no finished face marked)",
        "detail_info": "Detail sheets: {sheets} ({typical} typical W/H/T, section + thick finish line on {face} face)",
        "thickness": "Thickness Th (mm)", "kerf": "Kerf / Cutting Allowance (mm)",
        "cos": "Perimeter COS Margin (mm)", "snap": "Endpoint Snap Tolerance (mm)",
        "min_area": "Minimum Panel Area (mm²)", "exclude_outer": "Exclude Overall Outer Border",
        "subtitle": "Path 2: ready 2D drawing → tagged shop drawing + detail sheets + Excel cutting list. Path 1: dimensioned 2D → 3D (intake).",
        "path2": "📐 Path 2 — Ready 2D → Cutting List",
        "path1": "🧊 Path 1 — 2D → 3D Model (Intake)",
        "upload": "Upload DXF Shop Drawing (.dxf)",
        "layer": "Detected DXF Layer (Optional)",
        "layer_custom": "Target Material Layer Name (Overrides dropdown if entered)",
        "layer_ph": "e.g. Stone layer",
        "all_layers": "All Layers",
        "summary": "Active Job Summary",
        "run": "🚀 Run Fabrication Engine",
        "running": "Processing target layer, classifying COS & detail sheets, and generating deliverables...",
        "loaded": "Loaded drawing",
        "no_pieces": "No closed panel boundaries were detected on layer '{layer}'. Try 'All Layers' or increase Endpoint Snap Tolerance (mm).",
        "missing_warn": "Some job fields are missing and marked MISSING_FIELD in the outputs — fill them in the sidebar; nothing was guessed.",
        "panels": "Total Panels", "tags": "Unique Tags", "area": "Total Net Area (m²)",
        "joints": "Joint Separators Excluded",
        "tab_list": "📋 Cutlist Schedule (one row per tag)",
        "tab_summary": "📦 Sheets & Wastage",
        "tab_export": "📥 Export Deliverables",
        "dl_excel": "📊 Download Excel Cutlist (.xlsx)",
        "dl_shop": "📐 Download Shop Drawing (.dxf)",
        "dl_detail": "🗂️ Download Detail Sheets (.dxf)",
        "path1_body": "Path 1 (dimensioned 2D drawing / image / DXF / DWG / clear hand sketch + photo → 3D STL + DWG, assembled + per-piece detail sheets, cutting list) is in intake: upload your inputs and dimensions here. 3D generation is not live in this app yet — no file is produced from this tab until it is built and proven.",
        "path1_upload": "Upload drawing / sketch / photo (dxf, dwg, pdf, png, jpg)",
        "path1_dims": "Overall dimensions, thickness, material, finish, notes",
        "path1_submit": "Submit Path 1 intake",
        "path1_done": "Intake received in this session only. Keep your original files; you will be asked for them when Path 1 opens.",
        "subscriber": "Subscriber",
        "mode": "Drawing Mode",
        "mode_elev": "Wall Elevation", "mode_floor": "Flooring Plan",
        "floor_detail_upload": "Upload Detail Sheets DXF (pattern / typical sheets, optional)",
        "floor_material_map": "Material code map (from legend, e.g. A=Stone One; B=Stone Two)",
        "floor_material_map_ph": "Leave empty to read the legend from the drawing; unmapped codes stay MISSING_FIELD",
        "floor_rules": "Flooring rules ON: listed = drawn face +50mm on COS sides, course-height snap, end-tile W COS, corner W/H COS, threshold at door openings +100W/+50H, typical-detail candidates flagged.",
        "floor_audit": "Audit findings (flagged, not guessed)",
        "dl_audit": "Download Audit (.json)",
        "workshop": "Workshop Name", "building": "Building", "area": "Area",
        "subject": "Subject", "floor": "Floor", "ext_int": "Ext/Int",
        "prj_code": "Project Code", "prepared": "Prepared by", "checked": "Checked by",
        "view_letter": "View Letter (e.g. D)", "view_name": "View Name (e.g. ELEVATION - A)",
        "logo": "Workshop Logo (PNG/JPG, optional)", "dl_logo": "Download Workshop Logo (ship with DXF)",
    },
    "ar": {
        "locked_title": "🔒 الاشتراك مطلوب",
        "locked_body": "محرك Gafy AI متاح لمشتركي Offery. افتحه من الرابط داخل Offery؛ وإذا انتهت صلاحية الرابط ارجع إلى Offery وافتحه من جديد.",
        "locked_config": "بوابة الاشتراك غير مهيأة بعد (سر الخادم مفقود). تواصل مع المسؤول.",
        "controls": "بيانات المشروع والتصنيع",
        "project": "اسم المشروع", "client": "العميل", "date": "التاريخ",
        "list_no": "رقم قائمة القص", "list_no_ph": "مثال D-0001",
        "material_profile": "نوع الخامة",
        "material": "المادة (نوع الرخام / الجرانيت / الحجر)",
        "material_ph": "مثال Carrara Marble",
        "finish": "التشطيب", "finish_other": "التشطيب (حدّد)",
        "finish_face": "وجه التشطيب (الخط التخين في السكشن)",
        "face_front": "الأمامي المكشوف — الافتراضي", "face_back": "الخلفي",
        "face_left": "الحافة اليسرى", "face_right": "الحافة اليمنى",
        "face_top": "الحافة العلوية", "face_bottom": "الحافة السفلية",
        "face_none": "لا شيء (بدون وجه مشطّب معلَّم)",
        "detail_info": "الديتيل شيتس: {sheets} ({typical} نموذجية W/H/T، سكشن + خط تخين على وجه {face})",
        "thickness": "السمك (مم)", "kerf": "بدل القص / الكيرف (مم)",
        "cos": "هامش القص في الموقع حول المحيط (مم)", "snap": "سماحية التقاط النقاط (مم)",
        "min_area": "أصغر مساحة قطعة (مم²)", "exclude_outer": "استبعاد الإطار الخارجي العام",
        "subtitle": "المسار 2: رسم 2D جاهز ← رسم تنفيذي بالتاجز + ديتيل شيتس + قائمة قص Excel. المسار 1: رسم 2D بالأبعاد ← 3D (استقبال طلبات).",
        "path2": "📐 المسار 2 — رسم 2D جاهز ← قائمة قص",
        "path1": "🧊 المسار 1 — 2D ← موديل 3D (استقبال)",
        "upload": "ارفع رسم DXF التنفيذي (.dxf)",
        "layer": "طبقة DXF المكتشفة (اختياري)",
        "layer_custom": "اسم طبقة المادة المستهدفة (يتجاوز القائمة عند إدخاله)",
        "layer_ph": "مثال Stone layer",
        "all_layers": "كل الطبقات",
        "summary": "ملخص المشروع الحالي",
        "run": "🚀 تشغيل محرك التصنيع",
        "running": "جارٍ معالجة الطبقة وتصنيف القص في الموقع والديتيل شيتس وإنتاج المخرجات...",
        "loaded": "تم تحميل الرسم",
        "no_pieces": "لم يتم اكتشاف حدود قطع مغلقة على الطبقة '{layer}'. جرّب «كل الطبقات» أو زوّد سماحية التقاط النقاط.",
        "missing_warn": "بعض بيانات المشروع ناقصة ومُعلَّمة MISSING_FIELD في المخرجات — املأها من الشريط الجانبي؛ لم يتم تخمين أي بيان.",
        "panels": "إجمالي القطع", "tags": "التاجز الفريدة", "area": "إجمالي المساحة الصافية (م²)",
        "joints": "فواصل الجوينت المستبعدة",
        "tab_list": "📋 قائمة القص (صف لكل تاج)",
        "tab_summary": "📦 الألواح والهالك",
        "tab_export": "📥 تنزيل المخرجات",
        "dl_excel": "📊 تنزيل قائمة القص Excel (.xlsx)",
        "dl_shop": "📐 تنزيل الرسم التنفيذي (.dxf)",
        "dl_detail": "🗂️ تنزيل الديتيل شيتس (.dxf)",
        "path1_body": "المسار 1 (رسم 2D بالأبعاد / صورة / DXF / DWG / سكتش يدوي واضح + صورة ← موديل 3D بصيغة STL + DWG وديتيل شيت للمجمّع ولكل قطعة وقائمة قص) في مرحلة استقبال الطلبات: ارفع المدخلات والأبعاد هنا. توليد الـ3D غير مفعّل في هذا التطبيق بعد — لا يُنتج أي ملف من هذا التبويب حتى يُبنى ويُثبت.",
        "path1_upload": "ارفع الرسم / السكتش / الصورة (dxf, dwg, pdf, png, jpg)",
        "path1_dims": "الأبعاد العامة والسمك والمادة والتشطيب والملاحظات",
        "path1_submit": "إرسال طلب المسار 1",
        "path1_done": "تم استقبال الطلب في هذه الجلسة فقط. احتفظ بملفاتك الأصلية؛ ستُطلب منك عند فتح المسار 1.",
        "subscriber": "المشترك",
        "mode": "وضع الرسم",
        "mode_elev": "واجهة حائط", "mode_floor": "مسقط أرضيات",
        "floor_detail_upload": "ارفع DXF الديتيل شيتس (باترن / شيتات نموذجية، اختياري)",
        "floor_material_map": "خريطة أكواد الخامة (من الليجند، مثال A=حجر واحد; B=حجر اتنين)",
        "floor_material_map_ph": "اتركها فارغة لقراءة الليجند من الرسم؛ الأكواد غير المعرّفة تبقى MISSING_FIELD",
        "floor_rules": "قواعد الأرضيات مفعّلة: المقاس = الوش المرسوم +50مم في جهات COS، تقريب ارتفاع الكورس، بلاطة النهاية W COS، الركن W/H COS، الـThreshold عند فتحات الأبواب +100 عرض/+50 ارتفاع، ومرشحي الديتيل النموذجي مُعلَّمون.",
        "floor_audit": "ملاحظات التدقيق (مُعلَّمة، غير مخمّنة)",
        "dl_audit": "تنزيل التدقيق (.json)",
        "workshop": "اسم الورشة", "building": "المبنى", "area": "المنطقة",
        "subject": "الموضوع", "floor": "الدور", "ext_int": "داخلي/خارجي",
        "prj_code": "كود المشروع", "prepared": "إعداد", "checked": "مراجعة",
        "view_letter": "حرف الفيو (مثال D)", "view_name": "اسم الفيو (مثال ELEVATION - A)",
        "logo": "لوجو الورشة (PNG/JPG، اختياري)", "dl_logo": "تنزيل لوجو الورشة (يُرفق مع DXF)",
    },
}

MATERIAL_OPTIONS = {
    "marble_granite": "Marble & Granite",
    "mdf_wood": "MDF & Wood Joinery",
    "aluminum_profile": "Aluminum Profiles",
    "stainless_steel": "Stainless Steel / Metals",
}
DEFAULT_KERFS = {"marble_granite": 4.0, "mdf_wood": 3.2, "aluminum_profile": 5.0, "stainless_steel": 1.5}


def find_logo_file() -> str | None:
    for candidate in LOGO_CANDIDATES:
        if os.path.exists(candidate):
            return candidate
    return None


def extract_dxf_layers_from_bytes(dxf_bytes: bytes) -> list:
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".dxf") as tmp:
            tmp.write(dxf_bytes)
            tmp_path = tmp.name
        doc = ezdxf.readfile(tmp_path)
        layers = {layer.dxf.name for layer in doc.layers if layer.dxf.name}
        for ent in doc.modelspace():
            l_name = getattr(ent.dxf, "layer", None)
            if l_name:
                layers.add(l_name)
        return sorted(layers)
    except Exception:
        return []
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)



def run_flooring_job(shop_path, detail_path, map_text, job,
                     excel_path, shop_dxf_path):
    """Flooring-plan mode (Phase 11): Ahmed's fixed flooring rules
    are ON in FlooringConfig defaults. Material codes come from
    the user map or the drawing legend, else MISSING_FIELD."""
    import json as _json
    cfg = FlooringConfig(
        material_code_map=parse_material_map(map_text) or None)
    res = extract_flooring(shop_path, detail_path, cfg)
    groups = flooring_cutting_groups(res)
    export_cutting_list_excel(excel_path, job, groups)
    export_flooring_shop_dxf(res, shop_dxf_path)
    rows = []
    for g in res["groups"]:
        for r in g["rows"]:
            rows.append({
                "Group": f"{g['letter']} {g['name']}", "Tag": r["tag"],
                "Pcs": r["pcs"], "W (mm)": r["w_mm"], "H (mm)": r["h_mm"],
                "Th (mm)": r["th_mm"], "Material": r["material"],
                "Finish": r["finish"], "Details Sheet": r["details_sheet"],
                "Remarks": r.get("remarks") or r.get("remarks_candidate") or "-",
                "Area (m2)": round(r["pcs"] * r["w_mm"] * r["h_mm"] / 1e6, 4),
            })
    if not rows:
        return None
    df = pd.DataFrame(rows)
    summary = pd.DataFrame(
        [(f"{g['letter']} {g['name']}",
          f"{len(g['rows'])} rows / {sum(r['pcs'] for r in g['rows'])} pcs")
         for g in res["groups"]], columns=["Metric", "Value"])
    with open(excel_path, "rb") as f:
        excel_bytes = f.read()
    with open(shop_dxf_path, "rb") as f:
        shop_bytes = f.read()
    return {
        "mode": "flooring", "material_key": "flooring",
        "total_pieces": int(df["Pcs"].sum()),
        "unique_tags": int(len(df)),
        "total_net_area": float(df["Area (m2)"].sum()),
        "joints_excluded": 0, "df_cutlist": df, "df_summary": summary,
        "excel_bytes": excel_bytes, "shop_dxf_bytes": shop_bytes,
        "detail_dxf_bytes": b"", "logo_bytes": b"", "logo_ship_name": "",
        "detail_sheets": 0, "typical_sheets": 0, "finish_face": "front",
        "audit": res["audit"],
        "audit_bytes": _json.dumps(res["audit"], ensure_ascii=False,
                                    indent=1).encode("utf-8"),
    }


def check_subscription() -> tuple[bool, dict | None, str]:
    """Verify the Offery-issued token server-side. Dev bypass is opt-in only."""
    if os.environ.get("GAFY_ALLOW_UNAUTHENTICATED_DEV") == "1":
        return True, {"sub": "dev", "plan": "dev"}, "dev"
    token = st.query_params.get("token")
    return verify_token(token, get_secret())


lang_label = st.sidebar.selectbox("Language / اللغة", ["English", "العربية"])
lang = "ar" if lang_label == "العربية" else "en"
t = T[lang]

if lang == "ar":
    st.markdown(
        "<style>.stApp{direction:rtl;text-align:right}</style>",
        unsafe_allow_html=True,
    )

logo_path = find_logo_file()
if logo_path:
    st.sidebar.image(logo_path, use_container_width=True)

authorized, payload, reason = check_subscription()
if not authorized:
    st.title(t["locked_title"])
    st.warning(t["locked_config"] if reason == "no_secret" else t["locked_body"])
    st.stop()

st.sidebar.caption(f"{t['subscriber']}: {payload.get('sub')} · {payload.get('plan')}")

st.sidebar.header(t["controls"])
project_name = st.sidebar.text_input(t["project"], value="")
client_name = st.sidebar.text_input(t["client"], value="")
job_date = st.sidebar.date_input(t["date"], value=date.today())
list_no = st.sidebar.text_input(t["list_no"], value="", placeholder=t["list_no_ph"])
workshop_name = st.sidebar.text_input(t["workshop"], value="")
building = st.sidebar.text_input(t["building"], value="")
area = st.sidebar.text_input(t["area"], value="")
subject = st.sidebar.text_input(t["subject"], value="")
floor = st.sidebar.text_input(t["floor"], value="")
ext_int = st.sidebar.text_input(t["ext_int"], value="")
prj_code = st.sidebar.text_input(t["prj_code"], value="")
prepared_by = st.sidebar.text_input(t["prepared"], value="")
checked_by = st.sidebar.text_input(t["checked"], value="")
view_letter = st.sidebar.text_input(t["view_letter"], value="A")
view_name = st.sidebar.text_input(t["view_name"], value="ELEVATION - A")
logo_upload = st.sidebar.file_uploader(t["logo"], type=["png", "jpg", "jpeg"], key="workshop_logo")

material_key = st.sidebar.selectbox(
    t["material_profile"],
    options=list(MATERIAL_OPTIONS.keys()),
    format_func=lambda k: MATERIAL_OPTIONS[k],
)
bg_material = st.sidebar.text_input(t["material"], value="", placeholder=t["material_ph"])
finish_choice = st.sidebar.selectbox(t["finish"], options=FINISHES)
finish = (
    st.sidebar.text_input(t["finish_other"], value="")
    if finish_choice == "Other"
    else finish_choice
)
finish_face = st.sidebar.selectbox(
    t["finish_face"],
    options=FINISH_FACE_OPTIONS,
    index=0,
    format_func=lambda f: t[f"face_{f}"],
)

thickness_mm = st.sidebar.number_input(t["thickness"], min_value=1, max_value=150, value=20, step=1)
kerf_val = st.sidebar.number_input(
    t["kerf"], min_value=0.0, max_value=50.0,
    value=float(DEFAULT_KERFS[material_key]), step=0.5,
)
cos_margin_val = st.sidebar.number_input(t["cos"], min_value=0.0, max_value=250.0, value=50.0, step=5.0)
snap_tol_val = st.sidebar.number_input(t["snap"], min_value=0.1, max_value=50.0, value=5.0, step=0.5)
min_area_val = st.sidebar.number_input(t["min_area"], min_value=0.1, max_value=10000.0, value=1.0, step=1.0)
exclude_outer_frame = st.sidebar.checkbox(t["exclude_outer"], value=True)

st.markdown(
    f"""
    <div style="background:linear-gradient(135deg,#0f172a 0%,#1e3a5f 100%);color:#fff;
                padding:1.25rem 1.5rem;border-radius:12px;margin-bottom:1.2rem;
                border-left:5px solid #38bdf8;">
        <h1 style="margin:0 0 .35rem 0;font-size:1.65rem;color:#fff;">⚙️ Gafy AI Engine</h1>
        <p style="margin:0;color:#cbd5e1;font-size:.95rem;">{t['subtitle']}</p>
    </div>
    """,
    unsafe_allow_html=True,
)

if "fabrication_results" not in st.session_state:
    st.session_state.fabrication_results = None

path2_tab, path1_tab = st.tabs([t["path2"], t["path1"]])

with path1_tab:
    st.info(t["path1_body"])
    st.file_uploader(
        t["path1_upload"],
        type=["dxf", "dwg", "pdf", "png", "jpg", "jpeg"],
        accept_multiple_files=True,
        key="path1_files",
    )
    st.text_area(t["path1_dims"], key="path1_notes")
    if st.button(t["path1_submit"], key="path1_submit_btn"):
        st.success(t["path1_done"])

with path2_tab:
    mode = st.radio(t["mode"], [t["mode_elev"], t["mode_floor"]],
                    horizontal=True, key="drawing_mode")
    flooring_mode = (mode == t["mode_floor"])
    if flooring_mode:
        st.info(t["floor_rules"])
    left_col, right_col = st.columns([2, 1], gap="large")
    detected_layers = []
    detail_upload = None
    floor_map_text = ""
    with left_col:
        uploaded_file = st.file_uploader(t["upload"], type=["dxf"])
        if flooring_mode:
            detail_upload = st.file_uploader(
                t["floor_detail_upload"], type=["dxf"], key="floor_detail")
            floor_map_text = st.text_input(
                t["floor_material_map"], value="",
                placeholder=t["floor_material_map_ph"], key="floor_map")
        if uploaded_file is not None:
            detected_layers = extract_dxf_layers_from_bytes(uploaded_file.getvalue())

        layer_choices = [t["all_layers"]] + detected_layers
        selected_layer_dropdown = st.selectbox(t["layer"], options=layer_choices, index=0)
        custom_layer_input = st.text_input(
            t["layer_custom"],
            value="" if selected_layer_dropdown == t["all_layers"] else selected_layer_dropdown,
            placeholder=t["layer_ph"],
        )

    target_layer_value = custom_layer_input.strip() if custom_layer_input.strip() else None

    with right_col:
        st.markdown(f"**{t['summary']}**")
        st.write(f"**{t['project']}:** {project_name or 'MISSING_FIELD'}")
        st.write(f"**{t['client']}:** {client_name or 'MISSING_FIELD'}")
        st.write(f"**{t['date']}:** {job_date.isoformat()}")
        st.write(f"**{t['list_no']}:** `{list_no or 'MISSING_FIELD'}`")
        st.write(f"**{t['material']}:** {bg_material or 'MISSING_FIELD'}")
        st.write(f"**{t['finish']}:** {finish or 'MISSING_FIELD'}")
        st.write(f"**{t['finish_face']}:** {t[f'face_{finish_face}']}")
        st.write(f"**{t['thickness']}:** `{thickness_mm}`")

    if uploaded_file is not None:
        current_sig = (
            f"{uploaded_file.name}_{uploaded_file.size}_{material_key}_{kerf_val}_"
            f"{cos_margin_val}_{snap_tol_val}_{min_area_val}_{thickness_mm}_"
            f"{bg_material}_{finish}_{finish_face}_{list_no}_{project_name}_{client_name}_"
            f"{mode}_{detail_upload.name if detail_upload else ''}_{detail_upload.size if detail_upload else 0}_{floor_map_text}_{job_date}_{target_layer_value}_{exclude_outer_frame}_{workshop_name}_{building}_{area}_{subject}_{floor}_{view_letter}_{view_name}_{logo_upload.name if logo_upload else ''}_{logo_upload.size if logo_upload else 0}"
        )
        if (
            st.session_state.fabrication_results is not None
            and st.session_state.fabrication_results.get("signature") != current_sig
        ):
            st.session_state.fabrication_results = None

        st.success(f"{t['loaded']}: `{uploaded_file.name}`")

        if st.button(t["run"], type="primary"):
            # Re-verify before processing: an expired token stops the job.
            ok, _, _ = check_subscription()
            if not ok:
                st.session_state.fabrication_results = None
                st.error(t["locked_body"])
                st.stop()
            with st.spinner(t["running"]):
                tmp_paths = []
                try:
                    with tempfile.NamedTemporaryFile(delete=False, suffix=".dxf") as tmp_file:
                        tmp_file.write(uploaded_file.getvalue())
                        tmp_dxf_path = tmp_file.name
                    tmp_excel_path = tmp_dxf_path.replace(".dxf", "_Cutlist.xlsx")
                    tmp_shop_dxf_path = tmp_dxf_path.replace(".dxf", "_Tagged_ShopDrawing.dxf")
                    tmp_detail_dxf_path = tmp_dxf_path.replace(".dxf", "_Detail_Sheets.dxf")
                    tmp_paths = [tmp_dxf_path, tmp_excel_path, tmp_shop_dxf_path, tmp_detail_dxf_path]

                    job = JobData(
                        workshop_name=workshop_name, date=job_date.isoformat(),
                        list_no=list_no, project=project_name, prj_code=prj_code,
                        client=client_name, building=building, area=area,
                        ext_int=ext_int, subject=subject, floor=floor,
                        prepared_by=prepared_by, checked_by=checked_by)
                    if flooring_mode:
                        tmp_detail_path = None
                        if detail_upload is not None:
                            with tempfile.NamedTemporaryFile(
                                    delete=False, suffix=".dxf") as df_:
                                df_.write(detail_upload.getvalue())
                                tmp_detail_path = df_.name
                            tmp_paths.append(tmp_detail_path)
                        floor_results = run_flooring_job(
                            tmp_dxf_path, tmp_detail_path, floor_map_text,
                            job, tmp_excel_path, tmp_shop_dxf_path)
                        if floor_results:
                            floor_results["signature"] = current_sig
                            st.session_state.fabrication_results = floor_results
                        else:
                            st.session_state.fabrication_results = None
                            st.warning(t["no_pieces"].format(
                                layer=t["all_layers"]))
                    else:
                        engine = UnifiedFabricationEngine(
                            dxf_path=tmp_dxf_path,
                            material_key=material_key,
                            custom_kerf=kerf_val,
                            target_layer=target_layer_value,
                            exclude_outer_frame=exclude_outer_frame,
                            snap_tolerance=snap_tol_val,
                            min_piece_area_mm2=min_area_val,
                            thickness_mm=thickness_mm,
                            cos_margin_mm=cos_margin_val,
                            background_material=bg_material,
                            list_no=list_no,
                            project_name=project_name,
                            client_name=client_name,
                            job_date=job_date.isoformat(),
                            finish=finish,
                        )
                        pieces = engine.process_geometry()
                        summary = engine.calculate_sheets_and_wastage()

                        if pieces:
                            grouped_rows = engine.grouped_cutlist_rows()
                            df_summary = pd.DataFrame(list(summary.items()), columns=["Metric", "Value"])
                            # Phase 2 formats: Ahmed cutting-list Excel + A4
                            # detail sheets, owner/job data only (sample stripped).
                            logo_tmp_path = ""
                            logo_bytes = b""
                            logo_ship_name = ""
                            if logo_upload is not None:
                                logo_bytes = logo_upload.getvalue()
                                logo_ship_name = "workshop-logo" + os.path.splitext(logo_upload.name)[1].lower()
                                with tempfile.NamedTemporaryFile(delete=False, suffix=os.path.splitext(logo_upload.name)[1]) as lf:
                                    lf.write(logo_bytes)
                                    logo_tmp_path = lf.name
                                tmp_paths.append(logo_tmp_path)
                            job = JobData(
                                workshop_name=workshop_name, date=job_date.isoformat(),
                                list_no=list_no, project=project_name, prj_code=prj_code,
                                client=client_name, building=building, area=area,
                                ext_int=ext_int, subject=subject, floor=floor,
                                prepared_by=prepared_by, checked_by=checked_by,
                                logo_path=logo_tmp_path, logo_filename=logo_ship_name,
                            )
                            rows = []
                            for gr in grouped_rows:
                                rows.append(CuttingRow(
                                    tag=str(gr.get("Tag", "")), pcs=float(gr.get("Qty", 0)),
                                    w_mm=float(gr.get("Cut Length + Kerf/COS (mm)", 0)),
                                    h_mm=float(gr.get("Cut Width + Kerf/COS (mm)", 0)),
                                    th_mm=float(gr.get("Th (mm)", thickness_mm)),
                                    material=str(gr.get("Stone / Material", "")),
                                    finish=str(gr.get("Finish", "")),
                                    details_sheet=str(gr.get("Details Sheet", "-")),
                                    remarks=str(gr.get("Remarks", "-")),
                                ))
                            # Phase 9 wiring: typical-detail planner (Phase 6)
                            # + section/thick finish line (Phase 7) in the
                            # Path 2 export. One representative piece per
                            # special tag; planner groups profile families,
                            # symbolic W/H/T on typical sheets, actual sizes
                            # stay in each cutting-list row, refs (R1, R2...)
                            # written back into the rows before Excel export.
                            specials_by_tag = {}
                            for piece in pieces:
                                if piece.get("Details Sheet") not in (None, "-", "PENDING"):
                                    specials_by_tag.setdefault(str(piece.get("Tag", "")), piece)
                            detail_pieces_by_tag = {
                                tag: DetailPiece(
                                    sheet_no="", tag_no=tag,
                                    points=pc.get("Polygon Points", []),
                                    material=str(pc.get("Stone / Material", "")),
                                    finish=str(pc.get("Finish", "")),
                                    th_mm=float(pc.get("Th (mm)", thickness_mm)),
                                    remarks=str(pc.get("Remarks", "")),
                                    finish_face=finish_face)
                                for tag, pc in specials_by_tag.items()
                            }
                            detail_plan = plan_detail_sheets_for_cutting_rows(
                                rows, detail_pieces_by_tag, finish_face=finish_face)
                            # Keep the on-screen schedule in sync with the
                            # planned detail-sheet refs.
                            ref_by_tag = {r.tag: r.details_sheet for r in rows}
                            for gr in grouped_rows:
                                gr["Details Sheet"] = ref_by_tag.get(
                                    str(gr.get("Tag", "")), gr.get("Details Sheet", "-"))
                            df_cutlist = pd.DataFrame(grouped_rows)
                            export_cutting_list_excel(
                                tmp_excel_path, job,
                                [CuttingGroup(view_letter or "A", view_name or "ELEVATION", rows)])
                            engine.export_processed_dxf(tmp_shop_dxf_path)
                            detail_info = {"sheets": 0, "typical_sheets": 0}
                            if detail_plan is not None:
                                detail_info = export_detail_sheets_dxf(
                                    tmp_detail_dxf_path, job, detail_plan.sheets,
                                    logo_ship_name=logo_ship_name)
                            else:
                                engine.export_detail_sheets_dxf(tmp_detail_dxf_path)
                            with open(tmp_excel_path, "rb") as f:
                                excel_bytes = f.read()
                            with open(tmp_shop_dxf_path, "rb") as f:
                                shop_dxf_bytes = f.read()
                            with open(tmp_detail_dxf_path, "rb") as f:
                                detail_dxf_bytes = f.read()

                            st.session_state.fabrication_results = {
                                "signature": current_sig,
                                "material_key": material_key,
                                "total_pieces": len(pieces),
                                "unique_tags": int(df_cutlist["Tag"].nunique()),
                                "total_net_area": float(df_cutlist["Total Area (m2)"].sum()),
                                "joints_excluded": len(engine.excluded_joint_separators),
                                "df_cutlist": df_cutlist,
                                "df_summary": df_summary,
                                "excel_bytes": excel_bytes,
                                "shop_dxf_bytes": shop_dxf_bytes,
                                "detail_dxf_bytes": detail_dxf_bytes,
                                "logo_bytes": logo_bytes,
                                "logo_ship_name": logo_ship_name,
                                "detail_sheets": detail_info.get("sheets", 0),
                                "typical_sheets": detail_info.get("typical_sheets", 0),
                                "finish_face": finish_face,
                            }
                        else:
                            st.session_state.fabrication_results = None
                            st.warning(t["no_pieces"].format(layer=target_layer_value or t["all_layers"]))
                except Exception as e:
                    st.session_state.fabrication_results = None
                    st.error(f"Error processing DXF file: {e}")
                finally:
                    for path in tmp_paths:
                        if path and os.path.exists(path):
                            os.remove(path)

    results = st.session_state.fabrication_results
    if results is not None:
        # Re-verify before showing downloads.
        ok, _, _ = check_subscription()
        if not ok:
            st.session_state.fabrication_results = None
            st.error(t["locked_body"])
            st.stop()

        if not all([project_name, client_name, list_no, bg_material, finish]):
            st.warning(t["missing_warn"])

        m1, m2, m3, m4 = st.columns(4)
        m1.metric(t["panels"], results["total_pieces"])
        m2.metric(t["tags"], results["unique_tags"])
        m3.metric(t["area"], f"{results['total_net_area']:.4f}")
        m4.metric(t["joints"], results["joints_excluded"])

        tab1, tab2, tab3 = st.tabs([t["tab_list"], t["tab_summary"], t["tab_export"]])
        with tab1:
            st.dataframe(results["df_cutlist"], use_container_width=True, hide_index=True)
        with tab2:
            st.dataframe(results["df_summary"], use_container_width=True, hide_index=True)
        with tab3:
            st.caption(t["detail_info"].format(
                sheets=results.get("detail_sheets", 0),
                typical=results.get("typical_sheets", 0),
                face=t[f"face_{results.get('finish_face', 'front')}"]))
            d1, d2, d3 = st.columns(3)
            file_prefix = list_no or "cutlist"
            with d1:
                st.download_button(
                    label=t["dl_excel"], data=results["excel_bytes"],
                    file_name=f"{file_prefix}_Cutlist_{results['material_key']}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True, key="dl_excel_btn",
                )
            with d2:
                st.download_button(
                    label=t["dl_shop"], data=results["shop_dxf_bytes"],
                    file_name=f"{file_prefix}_Tagged_ShopDrawing_{results['material_key']}.dxf",
                    mime="application/dxf", use_container_width=True, key="dl_shop_dxf_btn",
                )
            with d3:
                if results.get("mode") == "flooring":
                    st.download_button(
                        label=t["dl_audit"], data=results["audit_bytes"],
                        file_name=f"{file_prefix}_Flooring_Audit.json",
                        mime="application/json", use_container_width=True,
                        key="dl_audit_btn",
                    )
                else:
                    st.download_button(
                        label=t["dl_detail"], data=results["detail_dxf_bytes"],
                        file_name=f"{file_prefix}_Detail_Sheets_{results['material_key']}.dxf",
                        mime="application/dxf", use_container_width=True, key="dl_detail_dxf_btn",
                    )
        if results.get("mode") == "flooring" and results.get("audit"):
            st.markdown(f"**{t['floor_audit']}**")
            for finding in results["audit"]:
                st.write(f"- `{finding.get('finding')}`: "
                         f"{finding.get('detail', '')}")
