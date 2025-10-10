# app.py
import streamlit as st
import pandas as pd
import json
import io
import tempfile
import os

st.set_page_config(page_title="Live KPI VLOOKUP", layout="wide")
st.title("Live KPI VLOOKUP — JSON → Named Report")
st.write("Upload your live JSON (messages) and a KPID lookup CSV. The app will merge and give you a sorted Excel report.")

# ---------------- Helpers ----------------
def safe_load_json(uploaded_file):
    try:
        raw = json.load(uploaded_file)
        return raw
    except Exception as e:
        st.error(f"Failed to parse JSON: {e}")
        return None

def find_messages(obj):
    # If top-level is list of dicts -> return it
    if isinstance(obj, list) and obj and isinstance(obj[0], dict):
        return obj
    # If dict with 'messages' key
    if isinstance(obj, dict):
        for key in ("messages","Messages","data","rows","records"):
            if key in obj and isinstance(obj[key], (list, dict)):
                val = obj[key]
                if isinstance(val, list):
                    return val
                # if nested dict with list under keys, try to find list of dicts
        # try to search nested values
        stack = [obj]
        while stack:
            cur = stack.pop()
            if isinstance(cur, dict):
                for v in cur.values():
                    if isinstance(v, list) and v and isinstance(v[0], dict):
                        return v
                    stack.append(v)
            elif isinstance(cur, list):
                for v in cur:
                    stack.append(v)
    return None

def infer_lookup_df(uploaded_lookup):
    # try reading flexible CSVs: headerless or with headers
    try:
        uploaded_lookup.seek(0)
        df = pd.read_csv(uploaded_lookup, header=None, dtype=str)
        if df.shape[1] >= 2:
            df = df.iloc[:, :2]
            df.columns = ["ID", "Name"]
        else:
            # try with header row
            uploaded_lookup.seek(0)
            df = pd.read_csv(uploaded_lookup, dtype=str)
            # try to find columns
            cols = [c.lower() for c in df.columns]
            if "id" in cols and ("name" in cols or "kpi_name" in cols):
                # rename accordingly
                rename_map = {}
                for c in df.columns:
                    lc = c.lower()
                    if lc == "id": rename_map[c] = "ID"
                    if lc in ("name","kpi_name"): rename_map[c] = "Name"
                df = df.rename(columns=rename_map)[["ID","Name"]]
            else:
                # fallback: take first two columns
                df = df.iloc[:, :2]
                df.columns = ["ID","Name"]
        df["ID"] = df["ID"].astype(str).str.strip()
        df["Name"] = df["Name"].astype(str).str.strip()
        return df
    except Exception as e:
        st.error(f"Failed to read lookup CSV: {e}")
        return None

def case_insensitive_rename(df, mapping_targets):
    """Find columns in df that match any of mapping_targets (case-insensitive) and rename them to target keys."""
    # mapping_targets: dict target_key -> list of variants
    cols_lower = {c.lower(): c for c in df.columns}
    rename_map = {}
    for target, variants in mapping_targets.items():
        for v in variants:
            v_l = v.lower()
            if v_l in cols_lower:
                rename_map[cols_lower[v_l]] = target
                break
            # partial contains match
            for col_l, orig in cols_lower.items():
                if v_l in col_l:
                    rename_map[orig] = target
                    break
            if target in rename_map.values():
                break
    if rename_map:
        df = df.rename(columns=rename_map)
    return df

# ---------------- UI: uploads ----------------
st.markdown("**Step 1 — Upload files**")
col1, col2 = st.columns([2,2])
with col1:
    uploaded_json = st.file_uploader("Upload live JSON file (messages)", type=["json"], accept_multiple_files=False)
with col2:
    uploaded_lookup = st.file_uploader("Upload KPID lookup CSV (ID,Name) — optional", type=["csv"], accept_multiple_files=False)

st.markdown("---")

if uploaded_json:
    with st.spinner("Parsing JSON and preparing report..."):
        uploaded_json.seek(0)
        data = safe_load_json(uploaded_json)
        if data is None:
            st.stop()

        messages = find_messages(data)
        if messages is None:
            st.error("Could not find a list of message records inside the JSON. Ensure your JSON contains a 'messages' or top-level list of objects.")
            st.stop()

        df_raw = pd.DataFrame(messages)
        st.write("Detected fields (sample):", list(df_raw.columns)[:30])

        # ensure required keys exist (case-insensitive detection)
        mapping_targets = {
            "ID": ["kpiid", "kpiId", "kpi_id", "id"],
            "KPI Value": ["data", "value", "kpi_value", "kpiValue"],
            "Floor": ["floor", "storey", "level"],
            "Timestamp": ["timestamp", "time", "ts"]
        }
        df_proc = case_insensitive_rename(df_raw, mapping_targets)

        required = ["ID","KPI Value","Floor","Timestamp"]
        missing = [r for r in required if r not in df_proc.columns]
        if missing:
            st.warning(f"The JSON is missing some expected keys: {missing}. The app will continue but those fields may be empty.")
        # reduce to relevant columns if available
        available_cols = [c for c in required if c in df_proc.columns]
        df_live = df_proc[available_cols].copy()
        # normalize ID to string
        if "ID" in df_live.columns:
            df_live["ID"] = df_live["ID"].astype(str).str.strip()

        # Load lookup if provided, otherwise allow user to paste small lookup
        lookup_df = None
        if uploaded_lookup:
            uploaded_lookup.seek(0)
            lookup_df = infer_lookup_df(uploaded_lookup)
        else:
            st.info("No lookup CSV uploaded. If you want names instead of IDs, upload a two-column CSV (ID,Name).")
            # small text area for manual mapping optional
            manual = st.text_area("Optional: paste small CSV lines (ID,Name) — one per line", height=120, placeholder="e.g.\n101,Door Friction\n102,Door Speed Error")
            if manual and manual.strip():
                try:
                    lookup_df = pd.read_csv(io.StringIO(manual), header=None, names=["ID","Name"], dtype=str)
                    lookup_df["ID"] = lookup_df["ID"].astype(str).str.strip()
                    lookup_df["Name"] = lookup_df["Name"].astype(str).str.strip()
                    st.success("Manual lookup parsed.")
                except Exception as e:
                    st.error(f"Failed to parse manual lookup input: {e}")

        # perform merge
        if lookup_df is not None and "ID" in df_live.columns:
            merged = pd.merge(df_live, lookup_df, on="ID", how="left")
        else:
            # if no lookup, create an empty Name column
            merged = df_live.copy()
            if "ID" in merged.columns:
                merged["Name"] = merged["ID"]
            else:
                merged["Name"] = ""

        # reorder columns (Name first)
        cols_order = []
        if "Name" in merged.columns: cols_order.append("Name")
        if "ID" in merged.columns: cols_order.append("ID")
        if "KPI Value" in merged.columns: cols_order.append("KPI Value")
        if "Floor" in merged.columns: cols_order.append("Floor")
        if "Timestamp" in merged.columns: cols_order.append("Timestamp")

        merged = merged[cols_order]

        # Sort by Timestamp if possible (try numeric then datetime)
        if "Timestamp" in merged.columns:
            # try numeric sort
            merged["Timestamp_numeric"] = pd.to_numeric(merged["Timestamp"], errors="coerce")
            if merged["Timestamp_numeric"].notna().any():
                merged = merged.sort_values(by=["Timestamp_numeric"], ascending=True)
                merged = merged.drop(columns=["Timestamp_numeric"])
            else:
                # try datetime parse
                merged["Timestamp_dt"] = pd.to_datetime(merged["Timestamp"], errors="coerce", dayfirst=True)
                if merged["Timestamp_dt"].notna().any():
                    merged = merged.sort_values(by=["Timestamp_dt"], ascending=True)
                    merged = merged.drop(columns=["Timestamp_dt"])
                # else keep order

        # show preview and counts
        st.subheader("Preview of merged data")
        st.dataframe(merged.head(200))

        st.markdown(f"**Total records:** {len(merged)}")

        # prepare excel bytes
        buffer = io.BytesIO()
        try:
            with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
                merged.to_excel(writer, index=False, sheet_name="Merged")
            buffer.seek(0)
            btn = st.download_button("⬇ Download merged Excel report", data=buffer.getvalue(),
                                     file_name="Merged_KPI_Report.xlsx",
                                     mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            if btn:
                st.success("Download started.")
        except Exception as e:
            st.error(f"Failed to prepare Excel file for download: {e}")

        # Optional: show simple summary counts by Name
        if "Name" in merged.columns:
            st.markdown("### Summary counts by KPI name")
            summary = merged["Name"].value_counts().reset_index()
            summary.columns = ["Name","Count"]
            st.table(summary)

        st.info("If names are missing, update the KPID lookup CSV (ID,Name) and re-upload.")
