import json
from pathlib import Path

import streamlit as st

from main_get_elevation import generate_elevation_plot


CONFIG_PATH = Path(__file__).with_name("config.json")
DEFAULT_CONFIG = {
    "center_point": [47.3773652052483, 8.54845820139352],
    "vehicle_weight": 15000,
    "radius": 500.0,
    "min_resolution": 5,
}


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text())
        except Exception:
            st.warning(f"Could not read {CONFIG_PATH.name}, using defaults.")
    return DEFAULT_CONFIG.copy()


def save_config(config: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(config, indent=4))


st.set_page_config(page_title="Elevation Tool Settings", page_icon="⛰️", layout="centered")
st.title("Elevation Tool Settings")
st.caption("Adjust parameters below; changes are written to config.json automatically.")

current_config = load_config()

col1, col2 = st.columns(2)
with col1:
    latitude = st.number_input(
        "Center latitude",
        min_value=-90.0,
        max_value=90.0,
        value=float(current_config["center_point"][0]),
        format="%.8f",
        step=0.0001,
    )
with col2:
    longitude = st.number_input(
        "Center longitude",
        min_value=-180.0,
        max_value=180.0,
        value=float(current_config["center_point"][1]),
        format="%.8f",
        step=0.0001,
    )

vehicle_weight = st.number_input(
    "Vehicle weight (kg)",
    min_value=0.0,
    value=float(current_config["vehicle_weight"]),
    step=100.0,
)
radius = st.number_input(
    "Radius (m)",
    min_value=1.0,
    value=float(current_config["radius"]),
    step=10.0,
)
min_resolution = st.number_input(
    "Min resolution (m)",
    min_value=0.1,
    value=float(current_config["min_resolution"]),
    step=0.5,
)

new_config = {
    "center_point": [latitude, longitude],
    "vehicle_weight": vehicle_weight,
    "radius": radius,
    "min_resolution": min_resolution,
}

if new_config != current_config:
    save_config(new_config)
    st.success(f"Saved settings to {CONFIG_PATH.name}")
else:
    st.info("Settings are up to date.")

if st.button("Start elevation run"):
    save_config(new_config)
    with st.spinner("Running elevation workflow..."):
        fig, stats = generate_elevation_plot(new_config)
    st.success("Elevation analysis complete.")
    if stats:
        st.write(
            {
                "profiles_found": stats["total_profiles_found"],
                "total_edges": stats["total_edges"],
                "max_drop_m": stats["dh_max"],
                "energy_buffer_kwh": stats["energy_buffer_kwh"],
            }
        )
    st.pyplot(fig, clear_figure=False)
