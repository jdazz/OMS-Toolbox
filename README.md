# Downhill Energy Buffer Estimator

The **Downhill Energy Buffer Estimator** is a geospatial analysis tool designed to compute the **worst-case downhill gravitational energy** that a vehicle may encounter within a defined area.  
It was originally developed as part of the **Swiss EBus Plus** project to support optimal energy buffer management for electric buses.

The tool helps engineers and planners **dimension battery energy buffers** by estimating the maximum possible recuperation energy caused by real-world topography and road networks—independent of routing strategies or driving behavior.

---

## Purpose

Electric vehicles operating in hilly terrain can experience significant downhill energy recuperation. If not properly accounted for, this energy can exceed battery or buffer limits.

The Downhill Energy Buffer Estimator provides a **conservative, worst-case estimate** of this energy to support:
- Battery sizing
- Energy buffer dimensioning
- System safety validation
- Infrastructure and vehicle design studies

---

## How It Works

Given a center location and an analysis radius, the tool performs the following steps:

1. **Street Network Extraction**  
   Downloads the drivable road network from **OpenStreetMap** within the specified radius.

2. **Elevation Sampling**  
   Samples elevation profiles along all street segments using the **Swiss GeoAdmin API**.

3. **Worst-Case Descent Detection**  
   Identifies the **maximum reachable elevation drop** on the network relative to the center point.

4. **Energy Calculation**  
   Converts the elevation drop into a **conservative gravitational energy estimate** based on vehicle parameters.

5. **Visualization**  
   Generates elevation profile plots and maps highlighting critical downhill locations.

---

## Setup and Inputs

To run the estimator follow the next steps:

Install dependencies from `requirements.txt`, then start the app with `streamlit run app.py`.

Then, the user must provide:

### Location Parameters
- **Center location**  
  Defined either by geographic coordinates or by selecting a point on the map.
- **Analysis radius**  
  Specifies the area within which all roads are evaluated.

### Vehicle and Analysis Parameters
- **Vehicle mass**  
  Used to compute gravitational potential energy.
- **Sampling resolution**  
  Determines how finely elevation data is sampled along each road segment.

These inputs define the road network scope and directly influence the accuracy and conservativeness of the resulting energy estimate.

---

## Key Outputs

### Maximum Elevation Drop
The largest vertical descent found on the evaluated street network relative to the center point.

### Downhill Energy Buffer
The gravitational energy associated with the maximum elevation drop, representing a **worst-case recuperation scenario**.

### Elevation Profile Map
A visual representation of the street network:
- Roads are color-coded by elevation
- Critical low points and steep descents are highlighted


---

## Acknowledgements

This project was originally developed within the **Swiss EBus Plus** initiative.

**Main contributors:**
- Raphael Habermacher  
- Ilyas Seckin  
- Fabio Widmer  
- Mohammad Moradi  
- Christopher Onder  

Institute of Dynamic Systems and Control, ETH Zürich

---

## License

This project is released under the **MIT License**.
