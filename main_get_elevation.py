import osmnx as ox
import geopandas as gpd
from shapely.geometry import Point
import matplotlib.pyplot as plt
import matplotlib.colors as colors
import matplotlib.cm as cm
from matplotlib.collections import LineCollection
import contextily as ctx
import numpy as np
import pandas as pd
import math
from pyproj import Transformer
import time


from tqdm import tqdm
import requests
import json
from shapely.geometry import LineString

from shapely.geometry import LineString, MultiLineString


def get_profile_for_line(edge_wgs84,min_resolution):
    #Get elevation profile for a given linestring using the Swiss GeoAdmin Profile API
    line_wgs84 = edge_wgs84["geometry"]

    if isinstance(line_wgs84, MultiLineString):
        #A single steet can consist of a multilinestring (eg. multiple lanes in a street with different properties such as speed limit)
        #For Profile only the first linestring is considered
        line_wgs84 = line_wgs84.geoms[0]

    
    line_length = edge_wgs84["length"]

    n_points = max(2,int(line_length / min_resolution) + 1)
    
    #Transform to swiss coordinate system (LV95 / EPSG:2056)
    line_gdf = gpd.GeoSeries([line_wgs84],crs="EPSG:3857").to_crs(2056)
    coordinates_for_api = list(map(list,line_gdf.iloc[0].coords))
    
    current_length = len(coordinates_for_api)
    #Max URL Length for api is 4094 characters, which is reached at approx 80 coordinates
    #Using post instead of get could avoid this but somehow does not work with this api
    #Make multiple calls if necessary
    n_coords_max = 70
    n_calls = math.ceil(current_length / n_coords_max)
    
    height = np.array([])
    coords_3857 = np.array([])

    #make api calls in segments
    for i in range(n_calls):
        start_seg = i*n_coords_max
        end_seg = min(current_length,(i+1)*n_coords_max)

        #If last segment is only one point, extend by one point from previous segment
        if end_seg-start_seg ==1:
            start_seg = start_seg -1  

        coordinates_for_api_segment = coordinates_for_api[start_seg:end_seg]
        elevation_profiles_segment = api_call_line(coordinates_for_api_segment,n_points)

        #Convert to arrays and transform coordinates back to 3857
        height_sg = np.array([p["alts"]["COMB"] for p in elevation_profiles_segment],dtype=float)
        coords_lv95_seg = [(p["easting"], p["northing"]) for p in elevation_profiles_segment]

        transformer = Transformer.from_crs(2056, 3857, always_xy=True)
        coords_3857_seg = np.array([transformer.transform(x, y) for x, y in coords_lv95_seg])
        
        #Save profile as np arrays
        if i == 0:
            height = height_sg
            coords_3857 = coords_3857_seg
        else:    
            height = np.concatenate([height, height_sg])
            coords_3857 = np.concatenate([coords_3857, coords_3857_seg])


    return coords_3857, height
          


def api_call_line(coordinates_for_api,n_points):
    #Make api call to Swiss GeoAdmin Profile API
    geom_json = {
            "type": "LineString",
            "coordinates":coordinates_for_api
        }
    
    
    url = "https://api3.geo.admin.ch/rest/services/profile.json"

    params = {
        "geom": json.dumps(geom_json),
        "sr": 2056,
        "nb_points": n_points
    }

    #Try 3 times in Case Api is busy
    for i in range(3):
        r = requests.get(url, params=params)

        ACCEPT_STATUS = {200, 203, 206}

        

        if r.status_code in ACCEPT_STATUS:
            # Successful call
            break

        time.sleep(0.1)  # Wait 0.1s before retrying
        

    d = r.json()

    return d

def api_call_point(coord_lv95):
    """
    coord_lv95 = (E, N)  # LV95 (EPSG:2056)
    Returns elevation for a single point
    """

    e, n = coord_lv95

    url = "https://api3.geo.admin.ch/rest/services/height"

    params = {
        "easting": e,
        "northing": n,
        "sr": 2056,
    }

    # Retry logic
    for _ in range(3):
        r = requests.get(url, params=params)
        if r.status_code in {200, 203, 206}:
            break
        time.sleep(0.1)

    if r.status_code not in {200, 203, 206}:
        return None

    data = r.json()

    return data["height"]



def load_config(path="config.json"):
    with open(path, "r") as f:
        return json.load(f)


def generate_elevation_plot(config=None, stop_event=None):
    """
    Runs the elevation workflow and returns (matplotlib Figure, stats dict).
    If no config is provided, it is loaded from config.json.
    """
    if config is None:
        config = load_config()

    center_point = config["center_point"]
    radius = config["radius"]
    min_resolution = config["min_resolution"]

    #Get street network from OSM
    G = ox.graph_from_point(
                center_point, dist=int(radius * 1.05), network_type="drive"
            )
    nodes, edges = ox.graph_to_gdfs(G, nodes=True, edges=True)

    #Define center point in GeoPandas
    center_gdf = gpd.GeoSeries([Point(center_point[1], center_point[0])],  # lon, lat!
                               crs="EPSG:4326")

    #Transform to 3857 for distance calculations
    center_m = center_gdf.to_crs(3857)

    #Transform to Swiss coordinate system for API call
    center_ch = center_gdf.to_crs(2056)
    center_for_api = (center_ch.iloc[0].x, center_ch.iloc[0].y)
    #Get elevation of center point
    elevation_center = api_call_point(center_for_api)


    # Define cricle in Meter
    circle_m = center_m.buffer(radius)

    # Transform circle back to WGS84
    circle = circle_m.to_crs(4326).iloc[0]

    #Get all edges which lie within the circle (also partly)
    edges_circle = edges[edges.intersects(circle)]
    nodes_circle = nodes[nodes.intersects(circle)]

    #Get all edges which intersect with the circle
    edges_intersecting = edges[edges.intersects(circle)]

    #Clip the intersecting edges to the circle
    edges_clipped = edges_intersecting.copy()
    edges_clipped["geometry"] = edges_clipped.geometry.intersection(circle)
    edges_clipped = edges_clipped[~edges_clipped.geometry.is_empty]



    #Transform back to 3857 for plotting
    edges_3857 = edges_clipped.to_crs(3857)
    nodes_3857 = nodes_circle.to_crs(3857)

    #Prepare columns for profile data
    edges_3857["profile_height"] = None
    edges_3857["profile_coords"] = None

    #Prepare arrays for all points
    all_points_x = np.array([])
    all_points_y = np.array([])
    all_points_h = np.array([])
    transformer = Transformer.from_crs(2056, 3857, always_xy=True)


    profiles_to_plot = []
    total_profiles_found = 0

    #Get elevation profiles for all edges
    #Save profile in three ways: to plot directly, to save in edges geodataframe, and all points combined in numpy array
    for idx in tqdm(edges_3857.index):
        if stop_event is not None and stop_event.is_set():
            print("Stop requested, aborting elevation run...")
            raise SystemExit
        row = edges_3857.loc[idx]

        coords_3857, height = get_profile_for_line(row,min_resolution)
      
        if coords_3857.size == 0:
            continue
        else:
            total_profiles_found += 1
            points_x = coords_3857[:,0]
            points_y = coords_3857[:,1]
            
            all_points_x = np.concatenate([all_points_x, points_x])
            all_points_y = np.concatenate([all_points_y, points_y])
            all_points_h = np.concatenate([all_points_h, height])
            
            profiles_to_plot.append({"x": coords_3857[:,0], "y": coords_3857[:,1], "h": height})
            edges_3857.at[idx, "profile_height"] = height.tolist()
            edges_3857.at[idx, "profile_coords"] = coords_3857.tolist()


    all_heights = all_points_h

    #Get min elevation
    min_elevation = min(all_heights) if len(all_heights) > 0 else None
    dh_max = min_elevation - float(elevation_center) if min_elevation is not None else None
    energy_buffer = - dh_max * config["vehicle_weight"] * 9.81 /(3.6e6) if dh_max is not None else None
    print("Maximal Elevation drop: ", dh_max, "m")
    print("Required Energy Buffer: ", energy_buffer, "kWh")

    #Plotting
    fig, ax = plt.subplots(figsize=(9, 8))
    cmap = plt.cm.jet

    # Normalize heights for colormap
    if len(all_heights) > 0:
        norm = colors.Normalize(vmin=min(all_heights), vmax=max(all_heights))

        # Colorbar
        sm = plt.cm.ScalarMappable(cmap=cmap, norm=norm)
        sm.set_array([])
        plt.colorbar(sm, ax=ax, label="Elevation [m]", fraction=0.04, shrink=0.8)
    else:
        norm = None

    # Basemap for background
    edges_3857.plot(ax=ax, linewidth=1, edgecolor="black", zorder=3)
    ctx.add_basemap(ax, crs=edges_3857.crs.to_string(),
                    source=ctx.providers.OpenStreetMap.Mapnik)

    min_point_xy = None
    if len(all_points_h) > 0:
        min_idx = int(np.argmin(all_points_h))
        min_point_xy = (all_points_x[min_idx], all_points_y[min_idx])

    street_width = config["radius"] / 15000
    center_pt = center_m.iloc[0]
    ax.plot(
        center_pt.x,
        center_pt.y,
        marker="+",
        markersize=16,
        markeredgewidth=3.5,
        color="red",
        zorder=7,
        label="Center point",
    )

    #Plot each profile as a colored line
    for p in profiles_to_plot:
        x, y, h = p["x"], p["y"], p["h"]

        segments = np.stack([
            np.column_stack([x[:-1], y[:-1]]),
            np.column_stack([x[1:],  y[1:]])
        ], axis=1)

        lc = LineCollection(
            segments,
            array=h[:-1],   
            cmap=cmap,
            norm=norm,
            linewidths=5,
        )
        ax.add_collection(lc)

    if min_point_xy is not None:
        ax.scatter(
            [min_point_xy[0]],
            [min_point_xy[1]],
            color="red",
            s=50,
            marker="v",
            zorder=7,
            label="Minimal elevation",
        )
        ax.legend(loc="lower left")

    # Plot circle boundary
    circle_3857 = gpd.GeoSeries([circle], crs="EPSG:4326").to_crs(3857)
    circle_3857.plot(ax=ax, facecolor="none", edgecolor="green", linewidth=2)

    ax.set_title("Elevation Profiles of Streets")
    ax.set_axis_off()

    print('For', total_profiles_found, 'out of', len(edges_3857), 'streets, the elevation profile could be retrieved.')

    stats = {
        "total_profiles_found": total_profiles_found,
        "total_edges": len(edges_3857),
        "min_elevation": min_elevation,
        "center_elevation": elevation_center,
        "dh_max": dh_max,
        "energy_buffer_kwh": energy_buffer,
    }

    return fig, stats


if __name__ == "__main__":
    fig, _ = generate_elevation_plot()
    plt.show()
