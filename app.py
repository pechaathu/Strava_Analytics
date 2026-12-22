"""Personal Strava dashboard. Run locally with:  streamlit run app.py"""
import hashlib
import hmac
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


def sample_activities():
    """Made-up data, so the dashboard can be tried without logging in."""
    rng = np.random.default_rng(7)
    rows = []
    for day in pd.date_range(end=pd.Timestamp.now().normalize(), periods=420):
        if rng.random() > 0.55:
            continue
        sport = str(rng.choice(["Run", "Ride", "Walk"], p=[0.5, 0.3, 0.2]))
        km, kmh, climb = {"Run": (7, 10, 6), "Ride": (28, 24, 8), "Walk": (4, 5, 4)}[sport]
        km, kmh = km * rng.uniform(0.5, 1.6), kmh * rng.uniform(0.9, 1.12)
        rows.append({
            "id": len(rows), "name": f"Sample {sport.lower()}", "sport_type": sport,
            "start_date_local": (day + pd.Timedelta(hours=6)).isoformat() + "Z",
            "distance": km * 1000, "moving_time": km / kmh * 3600,
            "total_elevation_gain": km * climb * rng.uniform(0.5, 1.5),
        })
    return rows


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
    return df.sort_values("Date", ascending=False, ignore_index=True)


# ---------- 4. Charts ----------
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


# ---------- 5. Pages ----------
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


def dashboard():
    demo = st.session_state.get("demo", False)
    activities = load_data()

    st.title("My Strava Dashboard")
    if demo:
        st.info("This is made-up sample data.")
    if not activities:
        st.write("No activities found in this Strava account yet.")
        return
    df = prepare(activities)

    # A sport keeps its colour whatever the filters say. From the 4th on: "Other".
    dark = getattr(st.context.theme, "type", "light") == "dark"
    palette = ["#338ced", "#e76624", "#00a888"] if dark else ["#257de0", "#f47230", "#00b894"]
    sports = df["Sport"].value_counts().index.tolist()
    colors = dict(zip(sports, palette))
    df["Group"] = df["Sport"].where(df["Sport"].isin(colors), "Other")
    colors["Other"] = "#8a8a8a"

    # Filters
    ranges = {"Last 30 days": 30, "Last 90 days": 90, "Last 12 months": 365, "All time": None}
    left, middle, right = st.columns(3)
    chosen_range = left.selectbox("Period", list(ranges), index=2)
    chosen_sports = middle.multiselect("Sports", sports, placeholder="All sports")
    metric = right.selectbox("Measure", ["Distance (km)", "Time (h)", "Elevation (m)"])

    if chosen_sports:
        df = df[df["Sport"].isin(chosen_sports)]
    today = max(pd.Timestamp.now().normalize(), df["Date"].max().normalize())
    days = ranges[chosen_range]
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
            sport = st.selectbox("Sport", options, label_visibility="collapsed")
            show(speed_chart(current, sport, colors.get(sport, colors["Other"])))
        else:
            st.write("No activities with distance in this period.")

    st.subheader("Activities")
    table = current.drop(columns=["Group", "id"])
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

    left, middle, _ = st.columns([1, 1, 3])
    left.download_button("Download CSV", table.to_csv(index=False), "strava_activities.csv")
    if demo:
        if middle.button("Exit preview"):
            st.session_state.clear()
            st.rerun()
    else:
        if middle.button("Refresh data"):
            del st.session_state["activities"]
            st.rerun()
        st.caption("Powered by Strava")


handle_login_return()
if "token" in st.session_state or st.session_state.get("demo"):
    dashboard()
else:
    login_page()
