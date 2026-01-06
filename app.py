import contextlib
import io
import json
import re
import shutil
import threading
import multiprocessing
import sys
from datetime import datetime
from pathlib import Path

import pydeck as pdk
import geopandas as gpd
import streamlit as st

from main_get_elevation import generate_elevation_plot
from pyproj import Transformer
from shapely.geometry import Point
from shapely.ops import transform

try:
    if sys.platform != "win32":
        multiprocessing.set_start_method("fork", force=True)
except RuntimeError:
    pass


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


def wgs84_to_epsg(lat: float, lon: float, epsg: int) -> tuple[float, float]:
    transformer = Transformer.from_crs(4326, epsg, always_xy=True)
    x, y = transformer.transform(lon, lat)
    return x, y


def epsg_to_wgs84(x: float, y: float, epsg: int) -> tuple[float, float]:
    transformer = Transformer.from_crs(epsg, 4326, always_xy=True)
    lon, lat = transformer.transform(x, y)
    return lat, lon


def circle_polygon_wgs84(lon: float, lat: float, radius_m: float):
    """Return a WGS84 polygon for a meter-based buffer around a point."""
    pt = Point(lon, lat)
    to_m = Transformer.from_crs(4326, 3857, always_xy=True).transform
    to_deg = Transformer.from_crs(3857, 4326, always_xy=True).transform
    buffered = transform(to_m, pt).buffer(radius_m)
    return transform(to_deg, buffered)


class LiveLogger(io.TextIOBase):
    """Thread-friendly logger that mirrors stdout/stderr to a file."""

    def __init__(self, log_path: Path, lock: threading.Lock):
        super().__init__()
        self.log_path = log_path
        self.lock: threading.Lock = lock

    def write(self, data: str) -> int:
        if not data:
            return 0
        with self.lock:
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(data)
        return len(data)

    def flush(self) -> None:
        return None


@st.cache_resource(show_spinner=False)
def _run_job_registry() -> dict[str, dict]:
    return {}


RUN_JOBS: dict[str, dict] = _run_job_registry()


def _run_process_job(run_dir: Path, run_ts: str, config: dict) -> None:
    """Child process that performs the heavy elevation run and writes outputs."""
    log_path = run_dir / "live.log"
    logger = LiveLogger(log_path, threading.Lock())

    fig = None
    stats = None
    error: Exception | None = None

    with contextlib.redirect_stdout(logger), contextlib.redirect_stderr(logger):
        logger.write(f"Starting elevation run {run_ts}\n")
        try:
            (run_dir / "config_used.json").write_text(json.dumps(config, indent=4))
            fig, stats = generate_elevation_plot(config)
        except Exception as exc:  # noqa: BLE001
            error = exc
            logger.write(f"Error during run: {exc}\n")

    summary_logs = ""
    try:
        summary_logs = log_path.read_text()
    except Exception:
        pass

    summary = []
    summary.append(f"Run timestamp: {run_ts}")
    summary.append(f"Run folder: {run_dir}")
    summary.append(f"Input config: {json.dumps(config)}")
    if stats:
        summary.append(f"Stats: {json.dumps(stats)}")
    if error:
        summary.append(f"Error: {error}")
    summary.append("\n--- Logs ---\n")
    summary.append(summary_logs)
    (run_dir / "summary.txt").write_text("\n".join(summary))

    if fig is not None:
        fig.savefig(run_dir / "plot.png", bbox_inches="tight")
    if stats:
        (run_dir / "stats.json").write_text(json.dumps(stats, indent=4))


def run_elevation_worker(run_dir: Path, run_ts: str, config: dict, stop_event: threading.Event) -> None:
    run_dir.parent.mkdir(exist_ok=True)
    run_dir.mkdir(exist_ok=True, parents=True)
    RUN_JOBS[run_ts] = {"stop": stop_event}
    ctx = multiprocessing.get_context("fork" if sys.platform != "win32" else "spawn")
    process = ctx.Process(
        target=_run_process_job,
        args=(run_dir, run_ts, config),
        daemon=True,
    )
    process.start()
    RUN_JOBS[run_ts]["process"] = process

    process.join()

    run_status = "succeeded" if process.exitcode == 0 else "failed"
    final_dir = run_dir

    if stop_event.is_set():
        run_status = "cancelled"
        if process.is_alive():
            process.terminate()
            process.join()

    try:
        suffix = "_DONE" if run_status == "succeeded" else "_CANCELLED" if run_status == "cancelled" else "_FAILED"
        final_dir = run_dir.with_name(run_dir.name.replace("_IN_PROGRESS", suffix))
        run_dir.rename(final_dir)
        if run_status == "succeeded":
            shutil.make_archive(str(final_dir), "zip", root_dir=final_dir)
    except Exception as exc:  # noqa: BLE001
        try:
            with (run_dir / "live.log").open("a", encoding="utf-8") as fh:
                fh.write(f"Failed to finalize run folder: {exc}\n")
        except Exception:
            print(f"Failed to finalize run folder: {exc}")


def start_run(config: dict) -> None:
    """Start a run synchronously in the main thread to set state before render."""
    run_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    st.session_state["run_starting"] = True
    st.session_state["run_ts_pending"] = run_ts
    run_dir = Path("runs") / f"{run_ts}_IN_PROGRESS"
    run_dir.parent.mkdir(exist_ok=True)
    run_dir.mkdir(exist_ok=True, parents=True)
    save_config(config)
    stop_event = threading.Event()
    RUN_JOBS[run_ts] = {"stop": stop_event}
    thread = threading.Thread(
        target=run_elevation_worker,
        args=(run_dir, run_ts, config.copy(), stop_event),
        daemon=True,
    )
    thread.start()


@st.cache_resource(show_spinner=False)
def _swiss_shape():
    try:
        world = gpd.read_file(gpd.datasets.get_path("naturalearth_lowres"))
        switz = world[world.name == "Switzerland"]
        if switz.empty:
            return None
        return switz.to_crs(4326).geometry.iloc[0]
    except Exception:
        return None


def is_in_switzerland(lat: float, lon: float, buffer_deg: float = 0.5) -> bool:
    """
    Boundary check using Natural Earth Swiss polygon; falls back to bbox if unavailable.
    """
    shape = _swiss_shape()
    if shape is not None:
        buffered = shape.buffer(buffer_deg)
        return buffered.contains(Point(lon, lat))
    # Fallback coarse bbox
    return (45.8 - buffer_deg) <= lat <= (47.9 + buffer_deg) and (5.96 - buffer_deg) <= lon <= (10.49 + buffer_deg)


def extract_progress(log_text: str) -> float:
    """
    Parse tqdm-like progress lines to derive a 0..1 progress value.
    Looks for 'XX%|' first, falls back to 'a/b'.
    """
    percent_matches = re.findall(r"(\d+)%(?=\|)", log_text)
    if percent_matches:
        try:
            pct = int(percent_matches[-1])
            return max(0.0, min(1.0, pct / 100))
        except Exception:
            pass
    count_matches = re.findall(r"(\d+)\s*/\s*(\d+)", log_text)
    if count_matches:
        try:
            done, total = count_matches[-1]
            total_val = int(total)
            if total_val > 0:
                return max(0.0, min(1.0, int(done) / total_val))
        except Exception:
            pass
    return 0.0


st.set_page_config(page_title="Elevation Tool Settings", page_icon="⛰️", layout="centered")
st.title("Elevation Tool Settings")
#st.caption("Adjust parameters below; changes are written to config.json automatically.")

if "run_starting" not in st.session_state:
    st.session_state["run_starting"] = False
if "run_ts_pending" not in st.session_state:
    st.session_state["run_ts_pending"] = None

current_config = load_config()
runs_dir = Path("runs")
in_progress_runs = sorted([p for p in runs_dir.glob("*_IN_PROGRESS") if p.is_dir()], reverse=True)
current_run_dir = in_progress_runs[0] if in_progress_runs else None

# Clear pending flag once the pending run has finished
pending_ts = st.session_state.get("run_ts_pending")
if pending_ts and not current_run_dir:
    finished_match = (
        runs_dir / f"{pending_ts}_DONE",
        runs_dir / f"{pending_ts}_FAILED",
        runs_dir / f"{pending_ts}_CANCELLED",
    )
    if any(p.exists() for p in finished_match):
        st.session_state["run_starting"] = False
        st.session_state["run_ts_pending"] = None

hide_results = bool(current_run_dir) or st.session_state.get("run_starting", False)
if current_run_dir:
    st.caption("Auto-refreshing while run is in progress.")

coord_systems = {
    "Latitude/Longitude (WGS84)": {"epsg": 4326, "labels": ("Latitude", "Longitude")},
    "Swiss-projected coordinates (LV95)": {"epsg": 2056, "labels": ("Easting", "Northing")},
    "Swiss grid (CH1903)": {"epsg": 21781, "labels": ("Easting", "Northing")},
}

coord_options = list(coord_systems.keys())
selected_coord_default = st.session_state.get("coord_choice", coord_options[0])
if selected_coord_default not in coord_options:
    selected_coord_default = coord_options[0]
coord_choice = st.selectbox(
    "Coordinate system",
    coord_options,
    index=coord_options.index(selected_coord_default),
    key="coord_choice",
)
choice_meta = coord_systems[coord_choice]
current_lat, current_lon = current_config["center_point"]

if choice_meta["epsg"] == 4326:
    lat_input_mode = st.radio(
        "Input format",
        ["Decimal degrees", "Degrees, minutes, seconds"],
        horizontal=True,
        key="wgs84_input_mode",
    )
    col1, col2 = st.columns(2)
    with col1:
        if lat_input_mode == "Decimal degrees":
            latitude = st.number_input(
                "Center latitude",
                min_value=-90.0,
                max_value=90.0,
                value=float(current_lat),
                format="%.8f",
                step=0.0001,
                key="lat_decimal",
            )
        else:
            lat_deg = st.number_input("Lat degrees", value=int(current_lat), step=1, key="lat_deg")
            lat_min = st.number_input("Lat minutes", value=0, step=1, min_value=0, max_value=59, key="lat_min")
            lat_sec = st.number_input("Lat seconds", value=0.0, step=0.1, min_value=0.0, max_value=59.999, key="lat_sec")
            latitude = lat_deg + (lat_min / 60) + (lat_sec / 3600)
    with col2:
        if lat_input_mode == "Decimal degrees":
            longitude = st.number_input(
                "Center longitude",
                min_value=-180.0,
                max_value=180.0,
                value=float(current_lon),
                format="%.8f",
                step=0.0001,
                key="lon_decimal",
            )
        else:
            lon_deg = st.number_input("Lon degrees", value=int(current_lon), step=1, key="lon_deg")
            lon_min = st.number_input("Lon minutes", value=0, step=1, min_value=0, max_value=59, key="lon_min")
            lon_sec = st.number_input("Lon seconds", value=0.0, step=0.1, min_value=0.0, max_value=59.999, key="lon_sec")
            longitude = lon_deg + (lon_min / 60) + (lon_sec / 3600)
else:
    col1, col2 = st.columns(2)
    default_x, default_y = wgs84_to_epsg(current_lat, current_lon, choice_meta["epsg"])
    key_x = f"coord_x_{choice_meta['epsg']}"
    key_y = f"coord_y_{choice_meta['epsg']}"
    if key_x not in st.session_state:
        st.session_state[key_x] = float(default_x)
    if key_y not in st.session_state:
        st.session_state[key_y] = float(default_y)
    with col1:
        coord_x = st.number_input(
            choice_meta["labels"][0],
            format="%.3f",
            key=key_x,
        )
    with col2:
        coord_y = st.number_input(
            choice_meta["labels"][1],
            format="%.3f",
            key=key_y,
        )
    latitude, longitude = epsg_to_wgs84(coord_x, coord_y, choice_meta["epsg"])
    st.caption(f"Converted to WGS84 for saving: lat {latitude:.6f}, lon {longitude:.6f}")

vehicle_weight = st.number_input(
    "Vehicle weight (kg)",
    min_value=1.0,
    value=float(current_config["vehicle_weight"]),
    step=100.0,
)
radius = st.number_input(
    "Radius (m)",
    min_value=500.0,
    max_value=6000.0,
    value=float(current_config["radius"]),
    step=10.0,
)
min_resolution = st.number_input(
    "Resolution (m)",
    min_value=5.0,
    value=float(current_config["min_resolution"]),
    step=0.5,
)

new_config = {
    "center_point": [latitude, longitude],
    "vehicle_weight": vehicle_weight,
    "radius": radius,
    "min_resolution": min_resolution,
}

valid_coords = latitude is not None and longitude is not None and is_in_switzerland(latitude, longitude)
if not valid_coords:
    st.error("Coordinates must be inside Switzerland.")

if latitude is not None and longitude is not None and not hide_results:
    st.subheader("Preview")
    #st.caption("Quick look at the selected center and radius.")
    # Preview map with center point and radius circle
    circle_wgs84 = circle_polygon_wgs84(longitude, latitude, radius)
    polygon_coords = [list(coord) for coord in circle_wgs84.exterior.coords]
    view_state = pdk.ViewState(latitude=latitude, longitude=longitude, zoom=13)
    layers = [
        pdk.Layer(
            "PolygonLayer",
            data=[{"polygon": polygon_coords}],
            get_polygon="polygon",
            get_fill_color=[255, 140, 0, 60],
            get_line_color=[255, 140, 0, 200],
            line_width_min_pixels=2,
        ),
        pdk.Layer(
            "ScatterplotLayer",
            data=[{"lat": latitude, "lon": longitude}],
            get_position="[lon, lat]",
            get_fill_color=[0, 0, 0, 255],
            get_radius=30,
        ),
    ]
    st.pydeck_chart(
        pdk.Deck(
            map_style="https://basemaps.cartocdn.com/gl/voyager-gl-style/style.json",
            initial_view_state=view_state,
            layers=layers,
            tooltip={"text": "Center\nLat: {lat}\nLon: {lon}\nRadius: " + f"{radius:.0f} m"},
        )
    )
    st.divider()

if new_config != current_config and latitude is not None and longitude is not None:
    save_config(new_config)
    #st.info(f"Saved coordinates in WGS84: lat {latitude:.6f}, lon {longitude:.6f}")

start_disabled = bool(current_run_dir) or not valid_coords
if st.button("Start elevation run", disabled=start_disabled, on_click=start_run, args=(new_config.copy(),)):
    # on_click handles starting; rerun will occur automatically
    pass

if current_run_dir:
    st.info(f"Run in progress: {current_run_dir.name}")
    # Stop button
    run_id = current_run_dir.name.replace("_IN_PROGRESS", "")
    if st.button("Stop current run", type="secondary"):
        job = RUN_JOBS.get(run_id)
        if job:
            job["stop"].set()
            proc = job.get("process")
            if proc and proc.is_alive():
                proc.terminate()
                st.warning("Stop requested; terminating current run...")
            else:
                st.warning("Stop requested; finishing current step...")
        else:
            st.warning("Stop requested, but run control was not found. It may finish shortly.")
    live_log_path = current_run_dir / "live.log"
    live_logs = ""
    progress_val = 0.0
    if live_log_path.exists():
        try:
            raw_text = live_log_path.read_text()
            live_logs = "\n".join(reversed(raw_text.splitlines()))
            progress_val = extract_progress(raw_text)
        except Exception:
            live_logs = "(Could not read live log.)"
    progress_slot = st.empty()
    status_slot = st.empty()
    if progress_val < 0.001:
        status_slot.caption("Connecting to the Swiss GeoAdmin API...")
    else:
        status_slot.empty()
    progress_slot.progress(progress_val, text=f"{progress_val*100:.1f}% complete")
elif not hide_results:
    finished_runs = sorted(
        [p for p in runs_dir.glob("*_DONE") if p.is_dir()]
        + [p for p in runs_dir.glob("*_FAILED") if p.is_dir()]
        + [p for p in runs_dir.glob("*_CANCELLED") if p.is_dir()],
        reverse=True,
    )
    latest_finished = finished_runs[0] if finished_runs else None
    if latest_finished:
        st.subheader("Last completed run")
        status = "succeeded" if latest_finished.name.endswith("_DONE") else "failed" if latest_finished.name.endswith("_FAILED") else "cancelled"
        summary_text = "completed" if status == "succeeded" else "failed" if status == "failed" else "cancelled"
        if status == "succeeded":
            #st.success(f"Last run {latest_finished.name} {summary_text}. Results in {latest_finished}.")
            pass
        elif status == "failed":
            st.error(f"Last run {latest_finished.name} {summary_text}. See {latest_finished}.")
        else:
            st.warning(f"Last run {latest_finished.name} was cancelled.")

        stats_path = latest_finished / "stats.json"
        plot_path = latest_finished / "plot.png"
        log_path = latest_finished / "live.log"
        zip_path = latest_finished.with_suffix(latest_finished.suffix + ".zip") if latest_finished.suffix else Path(str(latest_finished) + ".zip")

        if stats_path.exists():
            try:
                stats_view = json.loads(stats_path.read_text())
                st.write(
                    {
                        "profiles_found": stats_view.get("total_profiles_found"),
                        "total_edges": stats_view.get("total_edges"),
                        "max_drop_m": stats_view.get("dh_max"),
                        "energy_buffer_kwh": stats_view.get("energy_buffer_kwh"),
                    }
                )
            except Exception:
                st.warning("Could not read stats.json for the last run.")
        if plot_path.exists():
            st.image(str(plot_path), caption="Elevation plot", use_container_width=True)
        if zip_path.exists():
            st.download_button(
                "Download last run zip",
                data=zip_path.read_bytes(),
                file_name=zip_path.name,
            )

if current_run_dir:
    import time

    time.sleep(1.5)
    st.rerun()


if not hide_results:
    completed_runs = sorted(
        [p for p in runs_dir.glob("*_DONE") if p.is_dir()]
        + [p for p in runs_dir.glob("*_FAILED") if p.is_dir()]
        + [p for p in runs_dir.glob("*_CANCELLED") if p.is_dir()],
        reverse=True,
    )

    if not completed_runs:
        #st.info("No completed runs yet.")
        pass
    else:
        st.subheader("Completed runs")
        options = ["No run selected"] + [p.name for p in completed_runs]
        selected = st.selectbox("Select a run to view", options)
        if selected != "No run selected":
            selected_path = runs_dir / selected
            stats_path = selected_path / "stats.json"
            plot_path = selected_path / "plot.png"
            zip_path = (
                selected_path.with_suffix(selected_path.suffix + ".zip")
                if selected_path.suffix
                else Path(str(selected_path) + ".zip")
            )

            if stats_path.exists():
                try:
                    stats_view = json.loads(stats_path.read_text())
                    st.write(stats_view)
                except Exception:
                    st.warning("Could not read stats.json for this run.")

            if plot_path.exists():
                st.image(str(plot_path), caption="Elevation plot", use_container_width=True)
            else:
                st.info("No plot found for this run.")

            if zip_path.exists():
                st.download_button(
                    "Download run zip",
                    data=zip_path.read_bytes(),
                    file_name=zip_path.name,
                )
            else:
                st.info("Zip archive not found for this run.")
