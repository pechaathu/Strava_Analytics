"""Personal Strava dashboard. Run locally with:  streamlit run app.py"""
import hashlib
import hmac
import re
import time
from urllib.parse import urlencode

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

AUTH_URL = "https://www.strava.com/oauth/authorize"
TOKEN_URL = "https://www.strava.com/oauth/token"
# Strava has announced a new API address, to be adopted by 1 June 2027. Change it here.
API_URL = "https://www.strava.com/api/v3"

st.set_page_config(page_title="My Strava Dashboard", page_icon="🏃", layout="wide")


# ---------- 1. Settings (read from Streamlit secrets, never from the code) ----------
def get_secret(name, default=""):
    try:
        return str(st.secrets.get(name, default)).strip()
    except FileNotFoundError:  # no secrets.toml yet
        return default


CLIENT_ID = get_secret("STRAVA_CLIENT_ID")
CLIENT_SECRET = get_secret("STRAVA_CLIENT_SECRET")
APP_URL = get_secret("APP_URL", "http://localhost:8501").rstrip("/")


# ---------- 2. Strava login ----------
# Coming back from Strava starts a new Streamlit session, so a remembered random
# "state" would be lost. Instead we sign a timestamp and check the signature.
def sign(text):
    return hmac.new(CLIENT_SECRET.encode(), text.encode(), hashlib.sha256).hexdigest()


def make_state():
    now = str(int(time.time()))
    return f"{now}.{sign(now)}"


def state_is_valid(state):
    issued, _, signature = state.partition(".")
    if not hmac.compare_digest(sign(issued).encode(), signature.encode()):
        return False
    return time.time() - int(issued) < 15 * 60


def login_url():
    return AUTH_URL + "?" + urlencode({
        "client_id": CLIENT_ID,
        "redirect_uri": APP_URL,
        "response_type": "code",
        "scope": "read,activity:read_all",
        "approval_prompt": "auto",
        "state": make_state(),
    })


def handle_login_return():
    """Strava sends the user back to this app with ?code=...&state=... in the URL."""
    params = st.query_params.to_dict()
    if "code" not in params and "error" not in params:
        return
    st.query_params.clear()

    if "error" in params:
        st.error("Strava access was not granted.")
    elif not CLIENT_SECRET or not state_is_valid(params.get("state", "")):
        st.error("That login link has expired. Please connect again.")
    elif "activity:read" not in params.get("scope", ""):
        st.error("Please leave the 'View data about your activities' box ticked.")
    else:
        response = requests.post(TOKEN_URL, timeout=30, data={
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "code": params["code"],
            "grant_type": "authorization_code",
        })
        if response.ok:
            st.session_state["token"] = response.json()["access_token"]
        else:
            st.error(f"Strava login failed ({response.status_code}): {response.text}")


# ---------- 3. Data ----------
def fetch_activities(token):
    activities, page = [], 1
    while True:
        response = requests.get(
            f"{API_URL}/athlete/activities",
            headers={"Authorization": f"Bearer {token}"},
            params={"per_page": 200, "page": page},
            timeout=60,
        )
        response.raise_for_status()
        batch = response.json()
        activities.extend(batch)
        if len(batch) < 200:
            return activities
        page += 1


def fetch_streams(token, activity_id):
    """Second-by-second recording of one activity. None if it has no GPS or distance."""
    response = requests.get(
        f"{API_URL}/activities/{activity_id}/streams",
        headers={"Authorization": f"Bearer {token}"},
        params={"keys": "time,distance,latlng,cadence,heartrate", "key_by_type": "true"},
        timeout=60,
    )
    if response.status_code == 404:
        return None
    response.raise_for_status()
    data = {name: stream["data"] for name, stream in response.json().items()}
    return data if "time" in data and "distance" in data else None


def fetch_gear_name(token, gear_id):
    response = requests.get(
        f"{API_URL}/gear/{gear_id}", headers={"Authorization": f"Bearer {token}"}, timeout=30)
    response.raise_for_status()
    gear = response.json()
    return gear.get("name") or f"{gear.get('brand_name', '')} {gear.get('model_name', '')}".strip()


def decode_polyline(text):
    """Strava sends each route as compressed text (Google's encoded polyline format)."""
    points, position, i = [], [0, 0], 0
    while i < len(text):
        for axis in (0, 1):
            shift = value = 0
            while True:
                byte = ord(text[i]) - 63
                i += 1
                value |= (byte & 31) << shift
                shift += 5
                if byte < 32:
                    break
            position[axis] += ~(value >> 1) if value & 1 else value >> 1
        points.append((position[0] / 1e5, position[1] / 1e5))
    return points


def sample_route(metres, spacing=20):
    """Left-hand laps of about 1 km in a public park, for the preview only."""
    angle = np.arange(0, metres, spacing) / 160
    return list(zip(12.9763 + 160 * np.sin(angle) / 111_195,
                    77.5929 + 160 * np.cos(angle) / 108_350))


def sample_activities():
    """Made-up data: steady months, a break, a sudden build-up, then knee pain."""
    rng = np.random.default_rng(7)
    today = pd.Timestamp.now().normalize()
    plan = [(back, "Run", rng.uniform(3, 5), "Evening run") for back in range(200, 75, -3)]
    plan += [(back, "Walk", rng.uniform(2, 5), "Evening walk") for back in range(195, 5, -9)]
    plan += [(back, "Run", km, "Building up") for back, km in
             [(44, 4), (40, 5.5), (39, 6), (38, 7), (35, 7.5), (32, 6), (31, 8), (27, 10)]]
    plan += [(20, "Walk", 3, "Easy walk, knee 5/10"), (12, "Run", 3, "Trying a jog, knee 3/10")]
    rows = []
    for back, sport, km, name in plan:
        pace = (7.0 if sport == "Run" else 12.5) * rng.uniform(0.93, 1.07) * (1.05 if back < 50 else 1)
        rows.append({
            "id": len(rows), "name": name, "sport_type": sport,
            "start_date_local": (today - pd.Timedelta(days=back, hours=-19)).isoformat() + "Z",
            "distance": km * 1000, "moving_time": km * pace * 60,
            "total_elevation_gain": km * rng.uniform(0, 4),
            "route": sample_route(km * 1000), "gear_id": "Sample shoes",
        })
    return rows


def sample_streams(row):
    """Made-up recording that slows down slightly towards the end."""
    rng = np.random.default_rng(int(row["id"]))
    distance = np.arange(0, row["Distance (km)"] * 1000, 10.0)
    slowdown = 1 + rng.uniform(-0.02, 0.12) * distance / distance[-1]
    pace = row["Time (h)"] * 3600 / (row["Distance (km)"] * 1000) * slowdown * rng.normal(1, 0.04, len(distance))
    return {"distance": distance, "time": np.cumsum(pace * 10),
            "latlng": sample_route(distance[-1] + 10, 10)}


def prepare(activities):
    raw = pd.DataFrame(activities)
    df = pd.DataFrame({
        "id": raw["id"],
        "Name": raw["name"],
        "Sport": raw["sport_type"],
        # Strava labels local time with a "Z"; drop it and keep the local clock time.
        "Date": pd.to_datetime(raw["start_date_local"].str.rstrip("Z")),
        "Distance (km)": raw["distance"] / 1000,
        "Time (h)": raw["moving_time"] / 3600,
        "Elevation (m)": raw["total_elevation_gain"].fillna(0),
    })
    df["Speed (km/h)"] = (df["Distance (km)"] / df["Time (h)"]).where(
        (df["Distance (km)"] > 0) & (df["Time (h)"] > 0)
    )
    df["Pain flag"] = df["Name"].map(is_pain_flag)
    if "route" in raw:
        df["Route"] = raw["route"]
    else:
        maps = raw["map"] if "map" in raw else [None] * len(raw)
        df["Route"] = [decode_polyline((m.get("summary_polyline") or "") if isinstance(m, dict) else "")
                       for m in maps]
    df["Turns"] = df["Route"].map(net_turns).astype(float)
    df["Gear"] = raw["gear_id"] if "gear_id" in raw else None
    return df.sort_values("Date", ascending=False, ignore_index=True)


# ---------- 4. Knee and performance analysis ----------
RUN_SPORTS = {"Run", "TrailRun", "VirtualRun"}
PAIN_WORDS = re.compile(r"\b(injur(y|ed|ies)|pain(ful)?|knee|hurts?|sore|ache|aching)\b|🤕", re.I)
PAIN_FREE = re.compile(r"\b(no|zero|without)\s+(knee\s+)?pain\b|pain[\s-]*free|\bknee\s*0\b", re.I)
HOLD_DAYS = 14


def is_pain_flag(name):
    """Activity titles are the pain diary: 'knee 4/10' flags pain, 'knee 0/10' does not."""
    name = str(name)
    return bool(PAIN_WORDS.search(name)) and not PAIN_FREE.search(name)


def analyse_runs(df):
    """Runs only, oldest first, with the comparisons used by the charts."""
    runs = df[df["Sport"].isin(RUN_SPORTS) & (df["Distance (km)"] >= 0.5) & df["Speed (km/h)"].notna()]
    runs = runs.sort_values("Date", ignore_index=True)
    runs["Pace"] = 60 / runs["Speed (km/h)"]

    # Each run compared with the longest run of the 30 days before it.
    longest = []
    for date in runs["Date"]:
        recent = runs[(runs["Date"] < date) & (runs["Date"] >= date - pd.Timedelta(days=30))]
        longest.append(recent["Distance (km)"].max())
    runs["Longest before"] = pd.Series(longest, dtype=float)
    runs["Jump %"] = (runs["Distance (km)"] / runs["Longest before"] - 1) * 100
    runs["Jump"] = np.select(
        [runs["Jump %"].isna(), runs["Jump %"] > 30, runs["Jump %"] > 10],
        ["No run in the 30 days before", "Over 30% longer", "10-30% longer"], "Within 10%",
    )
    # Longer runs are naturally slower. Riegel's formula puts every run on a 5 km footing.
    runs["5k pace"] = runs["Pace"] * (5 / runs["Distance (km)"]) ** 0.06
    paced = runs.loc[runs["Distance (km)"] >= 1.5, "5k pace"]
    runs["Form"] = paced.rolling(5, min_periods=3).median()
    return runs


def net_turns(route):
    """Full turns made over a route: positive is left (counter-clockwise), negative is right.

    One lap of a loop is one turn. Left and right bends on the way cancel out.
    """
    if len(route) < 10:
        return np.nan
    lat, lon = np.radians(np.asarray(route, dtype=float)).T
    x, y = lon * np.cos(lat[0]) * 6_371_000, lat * 6_371_000
    along = np.append(0, np.cumsum(np.hypot(np.diff(x), np.diff(y))))
    keep = np.append(True, np.diff(along) > 0)
    along, x, y = along[keep], x[keep], y[keep]
    if along[-1] < 500:
        return np.nan
    grid = np.arange(0, along[-1], 25)  # every 25 m, which smooths out GPS wobble
    heading = np.arctan2(np.diff(np.interp(grid, along, y)), np.diff(np.interp(grid, along, x)))
    change = (np.diff(heading) + np.pi) % (2 * np.pi) - np.pi
    return change.sum() / (2 * np.pi)


def turn_summary(runs):
    """How one-sided the laps are. None if there are too few runs with laps to judge."""
    laps = runs.loc[runs["Turns"].abs() >= 0.95, "Turns"]
    if len(laps) < 5:
        return None
    left = (laps > 0).sum()
    side = "left" if left * 2 >= len(laps) else "right"
    count = left if side == "left" else len(laps) - left
    return {"side": side, "count": int(count), "runs": len(laps), "share": count / len(laps),
            "direction": "counter-clockwise" if side == "left" else "clockwise"}


def longest_streak(dates):
    """Most calendar days in a row with a run."""
    best = streak = 0
    previous = None
    for day in sorted(set(dates.dt.normalize())):
        streak = streak + 1 if previous is not None and (day - previous).days == 1 else 1
        best, previous = max(best, streak), day
    return best


def pain_episode_start(df):
    """First flag of the latest episode. 28 flag-free days separate two episodes."""
    flags = df.loc[df["Pain flag"], "Date"].sort_values()
    if flags.empty:
        return None
    gaps = flags.diff().dt.days
    return flags[gaps.isna() | (gaps >= 28)].iloc[-1].normalize()


def before_pain(runs, start):
    """What changed in the 4 weeks before pain was first flagged."""
    month = pd.Timedelta(days=28)
    window = runs[(runs["Date"] >= start - month) & (runs["Date"] < start)]
    earlier = runs[(runs["Date"] >= start - 2 * month) & (runs["Date"] < start - month)]
    if window.empty:
        return None
    return {
        "window": window,
        "km": window["Distance (km)"].sum(),
        "km earlier": earlier["Distance (km)"].sum(),
        "jumps": window[window["Jump %"] > 10],
        "streak": longest_streak(window["Date"]),
    }


def kilometre_splits(streams):
    """Pace of each kilometre, plus the change from the first to the last third."""
    distance = np.maximum.accumulate(np.asarray(streams["distance"], dtype=float))
    clock = np.asarray(streams["time"], dtype=float)
    if len(distance) < 10 or distance[-1] < 1000:
        return None, None

    def seconds_at(metres):
        return np.interp(metres, distance, clock)

    marks = np.append(np.arange(0, distance[-1], 1000), distance[-1])
    if len(marks) > 2 and marks[-1] - marks[-2] < 300:  # ignore a tiny last piece
        marks = marks[:-1]
    splits = pd.DataFrame({
        "Km": [f"{n + 1}" if b - a > 999 else f"{n + 1} (part)"
               for n, (a, b) in enumerate(zip(marks[:-1], marks[1:]))],
        "Pace": np.diff(seconds_at(marks)) / np.diff(marks) * 1000 / 60,
    })
    for key, label, factor in [("cadence", "Cadence", 2), ("heartrate", "Heart rate", 1)]:
        if key in streams:  # Strava counts cadence for one leg
            values = np.asarray(streams[key], dtype=float) * factor
            splits[label] = [
                values[(distance >= a) & (distance < b)].mean()
                if ((distance >= a) & (distance < b)).any() else np.nan
                for a, b in zip(marks[:-1], marks[1:])
            ]
    third = distance[-1] / 3
    first = seconds_at(third) - seconds_at(0)
    last = seconds_at(distance[-1]) - seconds_at(2 * third)
    return splits, (last / first - 1) * 100


# ---------- 5. Charts ----------
def style(fig, y_title):
    fig.update_layout(
        height=340, margin=dict(l=0, r=0, t=10, b=0), bargap=0.25, dragmode=False,
        legend=dict(orientation="h", y=1.02, yanchor="bottom", x=0, title=None),
        yaxis_title=y_title, xaxis_title=None,
    )
    fig.update_xaxes(showgrid=False)
    return fig


def show(fig):
    st.plotly_chart(fig, config={"displayModeBar": False})


def format_pace(minutes):
    seconds = round(minutes * 60)
    return f"{seconds // 60}:{seconds % 60:02d}"


def trend_chart(df, metric, freq, colors, start, end):
    """Stacked bars: total per week or month, split by sport."""
    period = "W-SUN" if freq == "Week" else "M"
    periods = pd.period_range(start, end, freq=period)
    totals = (
        df.assign(Period=df["Date"].dt.to_period(period))
        .pivot_table(index="Period", columns="Group", values=metric, aggfunc="sum")
        .reindex(periods).fillna(0)
    )
    fig = go.Figure()
    for sport in [s for s in colors if s in totals.columns]:
        label = "Week of %{x|%d %b %Y}" if freq == "Week" else "%{x|%b %Y}"
        fig.add_bar(
            x=totals.index.start_time, y=totals[sport], name=sport,
            marker=dict(color=colors[sport], cornerradius=3),
            hovertemplate=f"{label}<br>{sport}: %{{y:,.1f}}<extra></extra>",
        )
    fig.update_layout(barmode="stack", showlegend=True)
    return style(fig, metric)


def weekday_chart(df, metric, color):
    days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    totals = df.groupby(df["Date"].dt.dayofweek)[metric].sum().reindex(range(7), fill_value=0)
    fig = go.Figure(go.Bar(
        x=days, y=totals, marker=dict(color=color, cornerradius=3),
        hovertemplate="%{x}: %{y:,.1f}<extra></extra>",
    ))
    return style(fig, metric)


def speed_chart(df, sport, color):
    """One dot per activity. Pace for foot sports, km/h for everything else."""
    data = df[(df["Sport"] == sport) & df["Speed (km/h)"].notna()].sort_values("Date")
    on_foot = sport in {"Run", "TrailRun", "VirtualRun", "Walk", "Hike"}
    if on_foot:
        y = 60 / data["Speed (km/h)"]
        text, unit = [f"{format_pace(v)} /km" for v in y], "Pace (min/km)"
    else:
        y = data["Speed (km/h)"]
        text, unit = [f"{v:.1f} km/h" for v in y], "Speed (km/h)"
    fig = go.Figure(go.Scatter(
        x=data["Date"], y=y, mode="markers", marker=dict(size=9, color=color, opacity=0.8),
        customdata=list(zip(text, data["Distance (km)"])),
        hovertemplate="%{x|%d %b %Y}<br>%{customdata[0]}<br>%{customdata[1]:.1f} km<extra></extra>",
    ))
    style(fig, unit)
    if on_foot and len(y):
        fig.update_yaxes(autorange="reversed")  # faster is higher
        step = max(0.25, np.ceil((y.max() - y.min()) / 5 * 4) / 4)
        ticks = np.arange(np.floor(y.min()), y.max() + step, step)
        fig.update_yaxes(tickvals=ticks, ticktext=[format_pace(t) for t in ticks])
    return fig


def is_dark():
    return getattr(st.context.theme, "type", "light") == "dark"


def pace_axis(fig, values):
    """Show minutes as 7:30 and put faster paces at the top."""
    low, high = values.min(), values.max()
    step = max(0.25, np.ceil((high - low) / 5 * 4) / 4)
    ticks = np.arange(np.floor(low * 4) / 4, high + step, step)
    fig.update_yaxes(autorange="reversed", tickvals=ticks, ticktext=[format_pace(t) for t in ticks])


def mark_pain(fig, df, start):
    """Dotted line on each flagged day; only the first of a cluster gets a label."""
    red = "#eb6263" if is_dark() else "#dc3c3d"
    labelled = None
    for day in sorted(set(df.loc[df["Pain flag"] & (df["Date"] >= start), "Date"].dt.normalize())):
        fig.add_vline(x=day, line=dict(color=red, width=1.5, dash="dot"))
        if labelled is None or (day - labelled).days >= 28:
            fig.add_annotation(x=day, y=1, yref="paper", yanchor="bottom", text="Pain flagged",
                               showarrow=False, font=dict(size=12))
            labelled = day


JUMP_COLORS = {
    "Within 10%": "#8a8a8a", "10-30% longer": "#fbb315",
    "Over 30% longer": "#dc3c3d", "No run in the 30 days before": "#338ced",
}


def jump_chart(runs, df, start):
    fig = go.Figure()
    for label, color in JUMP_COLORS.items():
        part = runs[(runs["Jump"] == label) & (runs["Date"] >= start)]
        if part.empty:
            continue
        note = ["" if np.isnan(j) else f"<br>{j:+.0f}% vs longest of the 30 days before"
                for j in part["Jump %"]]
        fig.add_scatter(
            x=part["Date"], y=part["Distance (km)"], name=label, mode="markers",
            marker=dict(size=10, color=color), customdata=list(zip(part["Name"], note)),
            hovertemplate="%{x|%d %b %Y}: %{y:.1f} km%{customdata[1]}<br>%{customdata[0]}<extra></extra>",
        )
    style(fig, "Run distance (km)")
    fig.update_yaxes(rangemode="tozero")
    fig.update_layout(showlegend=True, legend=dict(y=-0.15, yanchor="top"), margin=dict(t=25))
    mark_pain(fig, df, start)
    return fig


def volume_chart(runs, df, start, end, color):
    """Running total of the last 7 days."""
    daily = runs.groupby(runs["Date"].dt.normalize())["Distance (km)"].sum()
    daily = daily.reindex(pd.date_range(daily.index.min(), end), fill_value=0)
    weekly = daily.rolling(7, min_periods=1).sum()
    weekly = weekly[weekly.index >= start]
    fig = go.Figure(go.Scatter(
        x=weekly.index, y=weekly, mode="lines", line=dict(color=color, width=2),
        hovertemplate="7 days to %{x|%d %b %Y}<br>%{y:.1f} km<extra></extra>",
    ))
    style(fig, "Km run in the last 7 days")
    fig.update_yaxes(rangemode="tozero")
    fig.update_layout(margin=dict(t=25))
    mark_pain(fig, df, start)
    return fig


def form_chart(runs, df, start, color):
    data = runs[runs["Form"].notna() & (runs["Date"] >= start)]
    fig = go.Figure()
    fig.add_scatter(
        x=data["Date"], y=data["5k pace"], name="Each run", mode="markers",
        marker=dict(size=8, color="#8a8a8a", opacity=0.7),
        customdata=[(format_pace(a), format_pace(p), d)
                    for a, p, d in zip(data["5k pace"], data["Pace"], data["Distance (km)"])],
        hovertemplate="%{x|%d %b %Y}<br>5 km equivalent: %{customdata[0]} /km"
                      "<br>Actual: %{customdata[1]} /km for %{customdata[2]:.1f} km<extra></extra>",
    )
    fig.add_scatter(
        x=data["Date"], y=data["Form"], name="Middle of last 5 runs", mode="lines",
        line=dict(color=color, width=2.5), hoverinfo="skip",
    )
    style(fig, "5 km equivalent pace (min/km)")
    fig.update_layout(showlegend=True, legend=dict(y=-0.15, yanchor="top"), margin=dict(t=25))
    pace_axis(fig, data["5k pace"])
    mark_pain(fig, df, start)
    return fig


def turns_chart(runs, df, start):
    data = runs[runs["Turns"].notna() & (runs["Date"] >= start)]
    colors = {"Left": "#338ced" if is_dark() else "#257de0", "Right": "#e76624" if is_dark() else "#f47230"}
    fig = go.Figure()
    for side, part in [("Left", data[data["Turns"] >= 0]), ("Right", data[data["Turns"] < 0])]:
        fig.add_bar(
            x=part["Date"].dt.normalize(), y=part["Turns"], name=f"{side} turns", width=20 * 3600 * 1000,
            marker_color=colors[side], customdata=list(zip(part["Turns"].abs(), part["Distance (km)"])),
            hovertemplate="%{x|%d %b %Y}<br>%{customdata[0]:.1f} full turns " + side.lower()
                          + "<br>%{customdata[1]:.1f} km<extra></extra>",
        )
    style(fig, "Net full turns")
    fig.update_layout(barmode="relative", showlegend=True, legend=dict(y=-0.15, yanchor="top"),
                      margin=dict(t=25))
    mark_pain(fig, df, start)
    return fig


def calendar_chart(df, start, end):
    """One square per day, darker for more distance."""
    first = start - pd.Timedelta(days=start.dayofweek)
    days = pd.date_range(first, end)
    km = df.groupby(df["Date"].dt.normalize())["Distance (km)"].sum().reindex(days, fill_value=0)
    grid = pd.DataFrame({"week": days - pd.to_timedelta(days.dayofweek, unit="D"),
                         "day": days.dayofweek, "km": km.values, "date": days.strftime("%d %b %Y")})
    amounts = grid.pivot(index="day", columns="week", values="km")
    scale = ([[0, "#2a2a2a"], [0.001, "#0e3d7e"], [1, "#9dc8f7"]] if is_dark()
             else [[0, "#efefef"], [0.001, "#cce3fd"], [1, "#0f4a96"]])
    fig = go.Figure(go.Heatmap(
        x=amounts.columns, y=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], z=amounts.values,
        customdata=grid.pivot(index="day", columns="week", values="date").values,
        colorscale=scale, zmin=0, zmax=max(1, km.max()), xgap=2, ygap=2, colorbar=dict(title="km", thickness=10),
        hovertemplate="%{customdata}<br>%{z:.1f} km<extra></extra>", hoverongaps=False,
    ))
    style(fig, None)
    fig.update_layout(height=250)
    fig.update_yaxes(autorange="reversed", showgrid=False)
    return fig


def base_map(fig, points):
    """Street map centred on the given points, zoomed to fit them."""
    lat, lon = np.asarray(points, dtype=float).T
    span = max(np.ptp(lat), np.ptp(lon) * np.cos(np.radians(lat.mean())), 0.002)
    fig.update_layout(
        height=480, margin=dict(l=0, r=0, t=0, b=0), dragmode="pan", hovermode="closest",
        map=dict(style="open-street-map", zoom=float(np.clip(np.log2(360 / span) - 0.6, 1, 17)),
                 center=dict(lat=float((lat.max() + lat.min()) / 2), lon=float((lon.max() + lon.min()) / 2))),
        legend=dict(orientation="h", y=-0.02, yanchor="top", x=0),
    )
    return fig


def show_map(fig):
    st.plotly_chart(fig, config={"scrollZoom": True, "displaylogo": False})


def route_map(streams):
    """Route coloured by pace, compared with the average pace of the same activity."""
    distance = np.maximum.accumulate(np.asarray(streams["distance"], dtype=float))
    clock = np.asarray(streams["time"], dtype=float)
    lat, lon = np.asarray(streams["latlng"], dtype=float).T
    grid = np.arange(0, distance[-1], 20)
    glat, glon = np.interp(grid, distance, lat), np.interp(grid, distance, lon)
    ends, starts = np.minimum(grid + 60, distance[-1]), np.maximum(grid - 40, 0)
    pace = (np.interp(ends, distance, clock) - np.interp(starts, distance, clock)) / (ends - starts)
    pace = pace * 1000 / 60
    relative = pace / (clock[-1] / distance[-1] * 1000 / 60) - 1

    fig = go.Figure()
    for name, mask, color in [
        ("Close to average", np.abs(relative) <= 0.05, "#555555"),
        ("Over 5% faster", relative < -0.05, "#1b64be"),
        ("Over 5% slower", relative > 0.05, "#e0560a"),
    ]:
        xs, ys, notes = [], [], []
        for n in np.flatnonzero(mask[:-1]):  # one short piece per 20 m, with gaps between groups
            note = f"{grid[n] / 1000:.1f} km: {format_pace(pace[n])} /km"
            ys += [glat[n], glat[n + 1], None]
            xs += [glon[n], glon[n + 1], None]
            notes += [note, note, ""]
        if xs:
            fig.add_scattermap(lat=ys, lon=xs, text=notes, name=name, mode="lines",
                               line=dict(color=color, width=4), hovertemplate="%{text}<extra></extra>")
    marks = np.arange(1000, distance[-1], 1000)
    if len(marks):
        fig.add_scattermap(
            lat=np.interp(marks, distance, lat), lon=np.interp(marks, distance, lon), mode="markers",
            name="Each km", marker=dict(size=9, color="#191919"),
            text=[f"{m / 1000:.0f} km" for m in marks], hovertemplate="%{text}<extra></extra>")
    for name, n, color in [("Start", 0, "#008a17"), ("Finish", -1, "#dc3c3d")]:
        fig.add_scattermap(lat=[lat[n]], lon=[lon[n]], mode="markers", name=name,
                           marker=dict(size=14, color=color), hovertemplate=name + "<extra></extra>")
    return base_map(fig, np.column_stack([lat, lon]))


def all_routes_map(df):
    fig = go.Figure()
    points = []
    for group, color in [("Runs", "#1b64be"), ("Other activities", "#e0560a")]:
        part = df[df["Sport"].isin(RUN_SPORTS) == (group == "Runs")]
        xs, ys, notes = [], [], []
        for _, row in part.iterrows():
            lat, lon = zip(*row["Route"])
            ys += [*lat, None]
            xs += [*lon, None]
            notes += [f"{row['Date']:%d %b %Y}: {row['Distance (km)']:.1f} km"] * (len(lat) + 1)
            points.append(np.median(row["Route"], axis=0))
        if xs:
            fig.add_scattermap(lat=ys, lon=xs, text=notes, name=group, mode="lines", opacity=0.45,
                               line=dict(color=color, width=3), hovertemplate="%{text}<extra></extra>")
    # Open on the usual area, so one far-away activity doesn't zoom the map out.
    centre = np.median(points, axis=0)
    near = [p for route in df["Route"] for p in route if np.abs(np.asarray(p) - centre).max() < 0.05]
    return base_map(fig, near)


def splits_chart(splits, color):
    fig = go.Figure(go.Scatter(
        x=splits["Km"], y=splits["Pace"], mode="lines+markers",
        line=dict(color=color, width=2), marker=dict(size=9),
        customdata=[format_pace(p) for p in splits["Pace"]],
        hovertemplate="Km %{x}: %{customdata} /km<extra></extra>",
    ))
    style(fig, "Pace (min/km)")
    pace_axis(fig, splits["Pace"])
    fig.update_xaxes(title="Kilometre", type="category")
    return fig


# ---------- 6. Pages ----------
def login_page():
    st.title("My Strava Dashboard")
    st.write("Connect your Strava account to see your activities.")
    if CLIENT_ID and CLIENT_SECRET:
        st.link_button("Connect with Strava", login_url(), type="primary")
        st.caption("Strava opens in a new tab, and your dashboard loads there.")
    else:
        st.info("Add STRAVA_CLIENT_ID and STRAVA_CLIENT_SECRET to the app's secrets to connect.")
    if st.button("Preview with sample data"):
        st.session_state["demo"] = True
        st.rerun()


def load_data():
    if st.session_state.get("demo"):
        return sample_activities()
    if "activities" not in st.session_state:
        try:
            with st.spinner("Loading your activities from Strava..."):
                st.session_state["activities"] = fetch_activities(st.session_state["token"])
        except requests.HTTPError as error:
            if error.response.status_code == 401:  # access tokens last about 6 hours
                st.session_state.clear()
                st.warning("Your Strava session has ended. Please connect again.")
                login_page()
            else:
                st.error(f"Strava error {error.response.status_code}: {error.response.text}")
            st.stop()
        except requests.RequestException:
            st.error("Could not reach Strava. Please reload the page in a minute.")
            st.stop()
    return st.session_state["activities"]


def km_text(value):
    return f"{value:.1f} km"


def knee_tab(df, runs, start, today, color):
    st.caption(
        "Strava can't see which leg hurts, or your tissue and joints. This tab shows changes in "
        "training load that often come before overuse pain. It can't diagnose the cause."
    )
    episode = pain_episode_start(df)

    # What to do about the next run
    flags = df.loc[df["Pain flag"], "Date"]
    days_since = (today - flags.max().normalize()).days if len(flags) else None
    if days_since is not None and days_since < HOLD_DAYS:
        st.error(
            f"**Next run: on hold.** Pain was last flagged on {flags.max():%d %b}. No distance is "
            f"suggested until {HOLD_DAYS} days pass without a flag. Running through knee pain is a "
            "question for a physiotherapist or doctor."
        )
    else:
        recent = runs[(runs["Date"] >= today - pd.Timedelta(days=30)) & ~runs["Pain flag"]]
        if len(flags):
            recent = recent[recent["Date"] > flags.max()]
        if recent.empty:
            st.info("**Next run:** no recent pain-free run to build on, so treat it as a fresh, short start.")
        else:
            base = recent["Distance (km)"].max()
            st.success(
                f"**Next run: {km_text(base * 1.1)} at most.** That is 10% beyond your longest "
                f"pain-free run of the last 30 days ({km_text(base)}). Stop earlier if the knee hurts."
            )

    # What changed before the pain
    found = before_pain(runs, episode) if episode is not None else None
    if found:
        st.subheader(f"The 4 weeks before pain was flagged on {episode:%d %b %Y}")
        a, b, c, d = st.columns(4)
        a.metric("Distance run", km_text(found["km"]), border=True)
        b.metric("The 4 weeks before that", km_text(found["km earlier"]), border=True)
        c.metric("Runs that jumped over 10%", f"{len(found['jumps'])} of {len(found['window'])}", border=True)
        d.metric("Most days in a row", found["streak"], border=True)

        points = []
        if found["km"] > 1.3 * found["km earlier"]:
            if found["km earlier"] >= 1:
                points.append(f"You ran **{found['km'] / found['km earlier']:.1f} times** the distance "
                              "of the 4 weeks before.")
            else:
                points.append("You went from almost no running straight into regular running.")
        for _, run in found["jumps"].iterrows():
            points.append(f"{run['Date']:%d %b}: **{km_text(run['Distance (km)'])}**, "
                          f"{run['Jump %']:.0f}% longer than your longest run of the previous 30 days "
                          f"({km_text(run['Longest before'])}).")
        if found["streak"] >= 3:
            points.append(f"You ran **{found['streak']} days in a row**, with no recovery day between.")
        laps = found["window"].loc[found["window"]["Turns"].abs() >= 0.95, "Turns"]
        if len(laps) >= 3 and (laps > 0).all() | (laps < 0).all():
            side = "left" if laps.iloc[0] > 0 else "right"
            points.append(f"All **{len(laps)} runs with laps turned {side}**, about "
                          f"{laps.abs().sum():.0f} full turns, with none the other way.")
        if points:
            st.markdown("\n".join(f"- {p}" for p in points))
        else:
            st.write("Your running load did not jump before this pain, so the cause may lie elsewhere.")
    elif episode is None:
        st.info("No pain is flagged yet. Put a rating such as **knee 4/10** in the Strava title of "
                "any run or walk, and this tab will show what changed before it.")
    else:
        st.write(f"Pain was flagged on {episode:%d %b %Y}, with no runs in the 4 weeks before it.")

    st.subheader("How big a step up was each run?")
    show(jump_chart(runs, df, start))
    st.caption(
        "Each run is compared with your longest run in the 30 days before it. In a study of 5,205 "
        "runners, injuries were more frequent when a single run went more than 10% beyond that. "
        "[Read the study](https://pmc.ncbi.nlm.nih.gov/articles/PMC12421110)"
    )
    turns = turn_summary(runs[runs["Date"] >= start])
    if turns:
        st.subheader("Which way do you turn?")
        if turns["share"] >= 0.8:
            st.warning(
                f"**{'All' if turns['share'] == 1 else str(turns['count']) + ' of'} your {turns['runs']} runs with laps turned {turns['side']}** "
                f"({turns['direction']}). That puts your {turns['side']} leg on the inside of the bend "
                "again and again, so your two legs aren't loaded equally."
            )
        else:
            st.write(f"Your laps are fairly balanced: {turns['count']} of {turns['runs']} turned {turns['side']}.")
        show(turns_chart(runs, df, start))
        st.caption(
            "Estimated from GPS. One lap of a loop counts as one full turn, and an about-turn as half. "
            "In a case study of a 24-hour race run only clockwise, about half of the leading runners "
            "asked had pain in the right knee, the inside one. That is a clue, not proof, for shorter runs. "
            "[Read the study](https://pmc.ncbi.nlm.nih.gov/articles/PMC7460473)"
        )

    st.subheader("Weekly running load")
    show(volume_chart(runs, df, start, today, color))
    st.caption("Useful as context. The same study found single long runs a clearer warning sign than weekly totals.")

    with st.expander("How to keep a pain diary, and when to get the knee checked"):
        st.markdown(
            "**Pain diary:** add a rating to the Strava title, such as *Evening run, knee 3/10*. Use "
            "*knee 0/10* for a pain-free day. Words like *pain*, *injury* or 🤕 also count as a flag.\n\n"
            "**Get medical help quickly if** the knee is very painful, badly swollen or a different "
            "shape, locks or gives way, can't take your weight, or is hot and red with a fever. "
            "[NHS guidance](https://www.nhs.uk/conditions/knee-pain/)"
        )


def performance_tab(df, runs, start, color):
    formed = runs[runs["Form"].notna()]
    shown = formed[formed["Date"] >= start]
    if shown.empty:
        st.write("There aren't enough runs in this period. Try a longer one.")
        return
    best, now = shown.loc[shown["Form"].idxmin()], shown.iloc[-1]
    a, b, c = st.columns(3)
    a.metric("Best form in this period", f"{format_pace(best['Form'])} /km", border=True)
    b.metric("Latest form", f"{format_pace(now['Form'])} /km", border=True)
    c.metric("Change from best", f"{round((now['Form'] - best['Form']) * 60):+d} s/km", border=True)
    st.caption(f"Best form was around {best['Date']:%d %b %Y}. Form is the middle value of your last 5 runs.")

    st.subheader("Where your pace dips")
    show(form_chart(runs, df, start, color))
    st.caption(
        "Every run is converted to an estimated 5 km pace, so short and long runs can be compared. "
        "Higher is faster. A dip can also mean you chose to run easy, which is often sensible."
    )

    st.subheader("What breaks do to you")
    rows = []
    for n in range(3, len(formed)):
        run, before = formed.iloc[n], formed.iloc[n - 3:n]
        gap = (run["Date"].normalize() - before["Date"].iloc[-1].normalize()).days
        if gap >= 7 and run["Date"] >= start:
            rows.append({
                "Back on": run["Date"], "Days without running": gap,
                "Pace before": format_pace(before["5k pace"].median()),
                "Pace on return": format_pace(run["5k pace"]),
                "Change (s/km)": round((run["5k pace"] - before["5k pace"].median()) * 60),
                "First run back (km)": run["Distance (km)"],
            })
    if rows:
        table = pd.DataFrame(rows)
        typical = table["Change (s/km)"].median()
        word = "slower" if typical > 0 else "faster"
        st.write(f"You had {len(table)} breaks of a week or more. Your first run back was typically "
                 f"**{abs(typical):.0f} s/km {word}** than your 3 runs before the break.")
        st.dataframe(table.iloc[::-1], hide_index=True, column_config={
            "Back on": st.column_config.DateColumn(format="D MMM YYYY"),
            "First run back (km)": st.column_config.NumberColumn(format="%.1f"),
        })
    else:
        st.write("No breaks of a week or more in this period.")


def load_streams(run):
    cache = st.session_state.setdefault("streams", {})
    if run["id"] not in cache:
        cache[run["id"]] = (sample_streams(run) if st.session_state.get("demo")
                            else fetch_streams(st.session_state["token"], run["id"]))
    return cache[run["id"]]


def inside_tab(runs, color):
    st.write("Compares the start and end of your runs, to show where you fade as you tire.")
    longer = runs[runs["Distance (km)"] >= 2].iloc[::-1].head(12)
    if longer.empty:
        st.write("No runs of 2 km or more yet.")
        return
    if not st.session_state.get("inside"):
        if not st.button(f"Analyse my last {len(longer)} runs", type="primary"):
            return
        st.session_state["inside"] = True
        st.rerun()

    results = {}
    try:
        with st.spinner("Reading your runs from Strava..."):
            for _, run in longer.iterrows():
                streams = load_streams(run)
                if streams:
                    splits, fade = kilometre_splits(streams)
                    if splits is not None:
                        results[run["id"]] = (run, splits, fade)
    except requests.HTTPError as error:
        code = error.response.status_code
        if code == 429:
            st.warning("Strava's request limit is reached. Try again in 15 minutes.")
        elif code == 401:
            st.warning("Your Strava session has ended. Reload the page and connect again.")
        else:
            st.error(f"Strava error {code}: {error.response.text}")
    except requests.RequestException:
        st.error("Could not reach Strava. Please try again in a minute.")
    if not results:
        st.write("No detailed recordings were available for these runs.")
        return

    fades = pd.Series({key: fade for key, (_, _, fade) in results.items()})
    a, b = st.columns(2)
    a.metric("Typical slow-down, first to last third", f"{fades.median():+.0f}%", border=True)
    b.metric("Runs that slowed by over 5%", f"{(fades > 5).sum()} of {len(fades)}", border=True)

    labels = {key: f"{run['Date']:%d %b %Y}, {run['Distance (km)']:.1f} km: {run['Name']}"
              for key, (run, _, _) in results.items()}
    chosen = st.selectbox("Run", list(labels), format_func=labels.get)
    _, splits, fade = results[chosen]
    st.subheader("Pace of each kilometre")
    show(splits_chart(splits, color))
    if fade > 5:
        st.write(f"You were **{fade:.0f}% slower** in the last third than the first. If the knee hurt "
                 "on this run, note which kilometre it started in.")
    elif fade < -5:
        st.write(f"You were **{-fade:.0f}% faster** in the last third than the first.")
    else:
        st.write("Your pace held steady from start to finish.")

    extra = [c for c in ["Cadence", "Heart rate"] if c in splits]
    if extra:
        st.dataframe(splits[["Km"] + extra].round(0), hide_index=True)
    else:
        st.info(
            "This run has no cadence or heart rate. Cadence is the most useful one to add for your "
            "knee: in lab studies, taking slightly quicker, shorter steps at the same speed reduced "
            "the load on the knee. [Read the study](https://pubmed.ncbi.nlm.nih.gov/20581720/)"
        )

    st.subheader("All analysed runs")
    st.dataframe(pd.DataFrame([{
        "Date": run["Date"], "Distance (km)": run["Distance (km)"],
        "Pace (min/km)": format_pace(run["Pace"]), "Slow-down (%)": fade, "Name": run["Name"],
    } for run, _, fade in results.values()]), hide_index=True, column_config={
        "Date": st.column_config.DateColumn(format="D MMM YYYY"),
        "Distance (km)": st.column_config.NumberColumn(format="%.1f"),
        "Slow-down (%)": st.column_config.NumberColumn(format="%+.0f"),
    })


def map_tab(df, start):
    mapped = df[(df["Route"].map(len) >= 2) & (df["Date"] >= start)]
    if mapped.empty:
        st.write("No activities with GPS in this period. Treadmill runs have no map.")
        return
    view = st.radio("View", ["One activity", "All routes"], horizontal=True, label_visibility="collapsed")
    if view == "All routes":
        show_map(all_routes_map(mapped))
        st.caption(f"{len(mapped)} activities with GPS. Stronger colour means you go there more often.")
    else:
        rows = {row["id"]: row for _, row in mapped.iterrows()}
        chosen = st.selectbox("Activity", list(rows), format_func=lambda key: (
            f"{rows[key]['Date']:%d %b %Y}, {rows[key]['Sport']} {rows[key]['Distance (km)']:.1f} km: "
            f"{rows[key]['Name']}"))
        row, streams = rows[chosen], None
        try:
            with st.spinner("Loading the route..."):
                streams = load_streams(row)
        except requests.RequestException:
            st.caption("Strava's detailed recording isn't available right now, so this is the simple route.")
        if (streams and len(streams.get("latlng", [])) == len(streams["distance"])
                and len(streams["distance"]) > 10 and streams["distance"][-1] > 200):
            show_map(route_map(streams))
        else:
            show_map(all_routes_map(mapped[mapped["id"] == chosen]))
        a, b, c = st.columns(3)
        a.metric("Distance", km_text(row["Distance (km)"]), border=True)
        speed = row["Speed (km/h)"]
        b.metric("Average pace", f"{format_pace(60 / speed)} /km" if speed > 0 else "-", border=True)
        turns = row["Turns"]
        c.metric("Net full turns", "-" if np.isnan(turns) else
                 f"{abs(turns):.1f} {'left' if turns > 0 else 'right'}", border=True)
    st.caption("Your routes can reveal where you live. Only you see this after logging in, but take care with screenshots.")


def gear_name(gear_id):
    names = st.session_state.setdefault("gear names", {})
    if gear_id not in names:
        try:
            names[gear_id] = (gear_id if st.session_state.get("demo")
                              else fetch_gear_name(st.session_state["token"], gear_id) or gear_id)
        except requests.RequestException:
            return f"Shoes {gear_id}"
    return names[gear_id]


def habits_tab(df, runs, start, today):
    current, recent = df[df["Date"] >= start], runs[runs["Date"] >= start]
    if current.empty:
        st.write("No activities in this period. Try a longer one.")
        return
    active = current["Date"].dt.normalize().nunique()
    weeks = max(1, ((today - start).days + 1) / 7)
    dates = pd.Series(sorted(set(current["Date"].dt.normalize())))
    a, b, c = st.columns(3)
    a.metric("Active days per week", f"{active / weeks:.1f}", border=True)
    b.metric("Longest gap between active days",
             f"{int(dates.diff().dt.days.max())} days" if len(dates) > 1 else "-", border=True)
    c.metric("Most days running in a row", longest_streak(recent["Date"]), border=True)

    st.subheader("Your training calendar")
    show(calendar_chart(df, start, today))
    st.caption("Distance per day, all sports. Look for gaps followed by a sudden dark patch.")

    if not recent.empty:
        st.subheader("Records in this period")
        weekly = recent.groupby(recent["Date"].dt.to_period("W-SUN"))["Distance (km)"].sum()
        longest = recent.loc[recent["Distance (km)"].idxmax()]
        records = [("Longest run", km_text(longest["Distance (km)"]), f"{longest['Date']:%d %b %Y}"),
                   ("Biggest week", km_text(weekly.max()), f"Week of {weekly.idxmax().start_time:%d %b %Y}")]
        for low, high in [(3, 5), (5, 8), (8, 15), (15, 100)]:
            part = recent[recent["Distance (km)"].between(low, high, inclusive="left")]
            if len(part):
                best = part.loc[part["Pace"].idxmin()]
                label = f"Fastest run of {low} to {high} km" if high < 100 else f"Fastest run over {low} km"
                records.append((label, f"{format_pace(best['Pace'])} /km over {km_text(best['Distance (km)'])}",
                                f"{best['Date']:%d %b %Y}"))
        st.dataframe(pd.DataFrame(records, columns=["Record", "Result", "Date"]), hide_index=True)

        paced = recent[recent["Distance (km)"] >= 1.5]
        morning = paced.loc[paced["Date"].dt.hour < 12, "5k pace"]
        evening = paced.loc[paced["Date"].dt.hour >= 16, "5k pace"]
        if len(morning) >= 3 and len(evening) >= 3:
            st.subheader("Morning or evening?")
            a, b = st.columns(2)
            a.metric(f"Morning ({len(morning)} runs)", f"{format_pace(morning.median())} /km", border=True)
            b.metric(f"Evening ({len(evening)} runs)", f"{format_pace(evening.median())} /km", border=True)
            st.caption("Typical pace, adjusted to 5 km. Small numbers of runs make this a rough guide.")

    shod = df[df["Gear"].notna() & df["Sport"].isin(RUN_SPORTS | {"Walk", "Hike"})]
    if not shod.empty:
        st.subheader("Shoes")
        table = shod.groupby("Gear").agg(
            Activities=("id", "count"), Km=("Distance (km)", "sum"),
            First=("Date", "min"), Last=("Date", "max"),
        ).sort_values("Km", ascending=False).reset_index()
        table["Gear"] = table["Gear"].map(gear_name)
        st.dataframe(table, hide_index=True, column_config={
            "Gear": "Shoes", "Km": st.column_config.NumberColumn(format="%.0f"),
            "First": st.column_config.DateColumn("First used", format="D MMM YYYY"),
            "Last": st.column_config.DateColumn("Last used", format="D MMM YYYY"),
        })
        st.caption("All time, counting only activities where you picked the shoes in Strava.")


def overview_tab(df, days, demo):
    # A sport keeps its colour whatever the filters say. From the 4th on: "Other".
    palette = ["#338ced", "#e76624", "#00a888"] if is_dark() else ["#257de0", "#f47230", "#00b894"]
    sports = df["Sport"].value_counts().index.tolist()
    colors = dict(zip(sports, palette))
    df["Group"] = df["Sport"].where(df["Sport"].isin(colors), "Other")
    colors["Other"] = "#8a8a8a"

    left, right = st.columns(2)
    chosen_sports = left.multiselect("Sports", sports, placeholder="All sports")
    metric = right.selectbox("Measure", ["Distance (km)", "Time (h)", "Elevation (m)"])

    if chosen_sports:
        df = df[df["Sport"].isin(chosen_sports)]
    today = max(pd.Timestamp.now().normalize(), df["Date"].max().normalize())
    start = today - pd.Timedelta(days=days - 1) if days else df["Date"].min().normalize()
    current = df[df["Date"] >= start]
    previous = None
    if days:
        before = start - pd.Timedelta(days=days)
        if df["Date"].min() < before + pd.Timedelta(days=1):  # history covers it fully
            previous = df[(df["Date"] >= before) & (df["Date"] < start)]

    if current.empty:
        st.write("No activities match these filters. Try a longer period.")
        return

    # Headline numbers
    def card(column, label, total, unit=""):
        delta = None
        if previous is not None and total(previous) > 0:
            change = (total(current) / total(previous) - 1) * 100
            delta = f"{change:+.0f}%"
        column.metric(label, f"{total(current):,.0f}{unit}", delta, border=True)

    a, b, c, d = st.columns(4)
    card(a, "Activities", len)
    card(b, "Distance", lambda x: x["Distance (km)"].sum(), " km")
    card(c, "Moving time", lambda x: x["Time (h)"].sum(), " h")
    card(d, "Elevation gain", lambda x: x["Elevation (m)"].sum(), " m")
    if previous is not None:
        st.caption(f"Percentages compare with the {days} days before.")

    freq = "Week" if (today - start).days <= 200 else "Month"
    st.subheader(f"{metric} per {freq.lower()}")
    show(trend_chart(current, metric, freq, colors, start, today))

    left, right = st.columns(2)
    with left:
        st.subheader(f"{metric} by weekday")
        show(weekday_chart(current, metric, palette[0]))
    with right:
        st.subheader("Pace and speed")
        options = [s for s in sports
                   if current.loc[current["Sport"] == s, "Speed (km/h)"].notna().any()]
        if options:
            sport = st.selectbox("Sport for pace", options, label_visibility="collapsed")
            show(speed_chart(current, sport, colors.get(sport, colors["Other"])))
        else:
            st.write("No activities with distance in this period.")

    st.subheader("Activities")
    table = current.drop(columns=["Group", "id", "Pain flag", "Route", "Turns", "Gear"])
    column_config = {
        "Date": st.column_config.DatetimeColumn(format="D MMM YYYY, HH:mm"),
        **{c: st.column_config.NumberColumn(format="%.1f")
           for c in ["Distance (km)", "Time (h)", "Speed (km/h)"]},
        "Elevation (m)": st.column_config.NumberColumn(format="%.0f"),
    }
    if not demo:
        table["Link"] = "https://www.strava.com/activities/" + current["id"].astype(str)
        column_config["Link"] = st.column_config.LinkColumn(display_text="View on Strava")
    st.dataframe(table, hide_index=True, column_config=column_config)

    st.download_button("Download CSV", table.to_csv(index=False), "strava_activities.csv")


def dashboard():
    demo = st.session_state.get("demo", False)
    activities = load_data()

    st.title("My Strava Dashboard")
    if demo:
        st.info("This is made-up sample data.")
    if not activities:
        st.write("No activities found in this Strava account yet.")
        return
    if "prepared" not in st.session_state:
        df = prepare(activities)
        st.session_state["prepared"] = df, analyse_runs(df)
    df, runs = (frame.copy() for frame in st.session_state["prepared"])

    ranges = {"Last 30 days": 30, "Last 90 days": 90, "Last 6 months": 182,
              "Last 12 months": 365, "All time": None}
    left, right = st.columns([2, 1], vertical_alignment="bottom")
    days = ranges[left.selectbox("Period", list(ranges), index=2)]
    if demo:
        if right.button("Exit preview"):
            st.session_state.clear()
            st.rerun()
    elif right.button("Refresh data"):
        for key in ["activities", "prepared", "streams", "inside"]:
            st.session_state.pop(key, None)
        st.rerun()

    today = max(pd.Timestamp.now().normalize(), df["Date"].max().normalize())
    start = today - pd.Timedelta(days=days - 1) if days else df["Date"].min().normalize()
    color = "#338ced" if is_dark() else "#257de0"

    knee, performance, routes, inside, habits, overview = st.tabs(
        ["Knee and load", "Performance", "Map", "Inside a run", "Habits", "Overview"])
    if runs.empty:
        for tab in (knee, performance, inside):
            tab.write("No runs found yet.")
    else:
        with knee:
            knee_tab(df, runs, start, today, color)
        with performance:
            performance_tab(df, runs, start, color)
        with inside:
            inside_tab(runs, color)
    with routes:
        map_tab(df, start)
    with habits:
        habits_tab(df, runs, start, today)
    with overview:
        overview_tab(df, days, demo)
    if not demo:
        st.caption("Powered by Strava")


handle_login_return()
if "token" in st.session_state or st.session_state.get("demo"):
    dashboard()
else:
    login_page()
