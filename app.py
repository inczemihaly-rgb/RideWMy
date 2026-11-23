import math
import random
import re
from datetime import datetime, timedelta
import json
import urllib.parse
import urllib.request
from flask import Flask, render_template, request, redirect, url_for, flash, session, jsonify
from sqlalchemy import inspect, text, or_
from sqlalchemy.exc import IntegrityError
from models import db, User, Car, Trip, Booking, Review, Notification

app = Flask(__name__)
app.secret_key = 'ridewmy_super_secret_key'

# XAMPP MySQL kapcsolódás
app.config['SQLALCHEMY_DATABASE_URI'] = 'mysql+pymysql://root:@localhost/ridewmy'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db.init_app(app)

def ensure_schema_updates():
    try:
        inspector = inspect(db.engine)
        tables = inspector.get_table_names()
        with db.engine.begin() as conn:
            if 'users' in tables:
                user_cols = [col['name'] for col in inspector.get_columns('users')]
                if 'security_question' not in user_cols:
                    conn.execute(text("ALTER TABLE users ADD COLUMN security_question VARCHAR(150) NULL"))
                if 'security_answer_hash' not in user_cols:
                    conn.execute(text("ALTER TABLE users ADD COLUMN security_answer_hash VARCHAR(255) NULL"))
            if 'trips' in tables:
                existing_cols = [col['name'] for col in inspector.get_columns('trips')]
                if 'smoking_allowed' not in existing_cols:
                    conn.execute(text("ALTER TABLE trips ADD COLUMN smoking_allowed TINYINT(1) DEFAULT 0"))
                if 'luggage_size' not in existing_cols:
                    conn.execute(text("ALTER TABLE trips ADD COLUMN luggage_size VARCHAR(20) DEFAULT 'small'"))
                if 'pets_allowed' not in existing_cols:
                    conn.execute(text("ALTER TABLE trips ADD COLUMN pets_allowed TINYINT(1) DEFAULT 0"))
                if 'is_completed' not in existing_cols:
                    conn.execute(text("ALTER TABLE trips ADD COLUMN is_completed TINYINT(1) DEFAULT 0"))
                if 'completion_notified' not in existing_cols:
                    conn.execute(text("ALTER TABLE trips ADD COLUMN completion_notified TINYINT(1) DEFAULT 0"))
            if 'notifications' in tables:
                notif_cols = [col['name'] for col in inspector.get_columns('notifications')]
                if 'booking_id' not in notif_cols:
                    conn.execute(text("ALTER TABLE notifications ADD COLUMN booking_id INT NULL"))
                if 'trip_id' not in notif_cols:
                    conn.execute(text("ALTER TABLE notifications ADD COLUMN trip_id INT NULL"))
    except Exception as e:
        print("Adatbázis séma frissítési figyelmeztetés:", e)

with app.app_context():
    db.create_all()
    ensure_schema_updates()

DAYS_HU = ["hétfő", "kedd", "szerda", "csütörtök", "péntek", "szombat", "vasárnap"]
MONTHS_HU = ["", "január", "február", "március", "április", "május", "június",
             "július", "augusztus", "szeptember", "október", "november", "december"]

def format_full_name(raw_name):
    if not raw_name:
        return ""
    parts = re.split(r'(\s+|-)', raw_name.strip())
    formatted = []
    for part in parts:
        if part and not part.isspace() and part != '-':
            formatted.append(part[0].upper() + part[1:])
        else:
            formatted.append(part)
    return "".join(formatted)

def validate_password_strength(password):
    if not password or len(password) < 8:
        return False, "A jelszónak legalább 8 karakter hosszúnak kell lennie."
    if not any(ch.isupper() for ch in password):
        return False, "A jelszónak tartalmaznia kell legalább egy nagybetűt."
    if not any(ch.islower() for ch in password):
        return False, "A jelszónak tartalmaznia kell legalább egy kisbetűt."
    if not any(ch.isdigit() for ch in password):
        return False, "A jelszónak tartalmaznia kell legalább egy számot."
    if not any(not ch.isalnum() for ch in password):
        return False, "A jelszónak tartalmaznia kell legalább egy speciális karaktert (pl. !@#$%._-)."
    return True, ""

def create_notification(user_id, title, message, link='/profile', icon='bi-bell-fill', booking_id=None, trip_id=None):
    if not user_id:
        return
    notif = Notification(
        user_id=user_id,
        booking_id=booking_id,
        trip_id=trip_id,
        title=title,
        message=message,
        link=link,
        icon=icon,
        is_read=False
    )
    db.session.add(notif)

def get_driver_rating_info(driver_id):
    try:
        driver_trips = Trip.query.filter_by(driver_id=driver_id).all()
        driver_trip_ids = [t.trip_id for t in driver_trips]
        if not driver_trip_ids:
            return "5.0", 0, "5.0 (0)"

        bookings_for_driver = Booking.query.filter(Booking.trip_id.in_(driver_trip_ids)).all()
        booking_ids = [b.booking_id for b in bookings_for_driver]
        if not booking_ids:
            return "5.0", 0, "5.0 (0)"

        user_reviews = Review.query.filter(Review.booking_id.in_(booking_ids)).all()
        count = len(user_reviews)
        if count == 0:
            return "5.0", 0, "5.0 (0)"

        avg_val = sum((r.rating or 0) for r in user_reviews) / count
        avg_str = f"{avg_val:.1f}"
        return avg_str, count, f"{avg_str} ({count})"
    except Exception:
        return "5.0", 0, "5.0 (0)"

def check_and_notify_completed_trips(user_id):
    if not user_id:
        return
    now = datetime.now()
    try:
        due_trips = Trip.query.filter(
            Trip.driver_id == user_id,
            or_(Trip.is_completed == False, Trip.is_completed.is_(None)),
            or_(Trip.completion_notified == False, Trip.completion_notified.is_(None)),
            Trip.estimated_arival_time.isnot(None),
            Trip.estimated_arival_time <= now
        ).all()

        if due_trips:
            for t in due_trips:
                t.completion_notified = True
                create_notification(
                    user_id,
                    "Befejezted az utadat?",
                    f"A(z) {t.start_city} → {t.destination_city} utazásod becsült érkezési ideje lejárt. Jelezd, ha megérkeztetek!",
                    link=f"/manage-ride/{t.trip_id}",
                    icon="bi-flag-fill",
                    trip_id=t.trip_id
                )
            db.session.commit()
            session.pop('seen_notif_sig', None)
    except Exception:
        db.session.rollback()

@app.context_processor
def inject_pending_notifications():
    pending_count = 0
    unread_notifs_data = []
    show_popup = False
    user_id = session.get('user_id')

    if user_id:
        try:
            check_and_notify_completed_trips(user_id)

            driver_trips = Trip.query.filter_by(driver_id=user_id).all()
            driver_trip_ids = [t.trip_id for t in driver_trips]
            pending_bookings_list = []

            if driver_trip_ids:
                pending_bookings_list = Booking.query.filter(
                    Booking.trip_id.in_(driver_trip_ids),
                    Booking.booking_status == False
                ).all()
                pending_count = len(pending_bookings_list)

            unread_notifs = Notification.query.filter_by(
                user_id=user_id,
                is_read=False
            ).order_by(Notification.created_at.desc()).all()

            covered_booking_ids = set()
            for n in unread_notifs:
                b_pending = False
                if n.booking_id:
                    covered_booking_ids.add(n.booking_id)
                    b_obj = db.session.get(Booking, n.booking_id)
                    if b_obj and not b_obj.booking_status:
                        b_pending = True

                trip_can_complete = False
                if n.trip_id and not n.booking_id and not (n.link or '').startswith('/reviews'):
                    t_obj = db.session.get(Trip, n.trip_id)
                    if t_obj and t_obj.driver_id == user_id and not t_obj.is_completed:
                        trip_can_complete = True

                is_review_prompt = bool(n.link and n.link.startswith('/reviews'))

                unread_notifs_data.append({
                    "id": n.notification_id,
                    "booking_id": n.booking_id,
                    "trip_id": n.trip_id,
                    "booking_pending": b_pending,
                    "trip_can_complete": trip_can_complete,
                    "is_review_prompt": is_review_prompt,
                    "link": n.link or "/profile",
                    "title": n.title or "Értesítés",
                    "message": n.message or "",
                    "icon": n.icon or "bi-bell-fill",
                    "time_str": n.created_at.strftime('%m.%d. %H:%M') if n.created_at else "Most"
                })

            for pb in pending_bookings_list:
                if pb.booking_id not in covered_booking_ids and pb.trip:
                    p_user = db.session.get(User, pb.pasinger_id)
                    p_name = p_user.full_name if p_user else "Egy utas"
                    unread_notifs_data.append({
                        "id": f"pending_{pb.booking_id}",
                        "booking_id": pb.booking_id,
                        "trip_id": pb.trip_id,
                        "booking_pending": True,
                        "trip_can_complete": False,
                        "is_review_prompt": False,
                        "link": "/profile#pending-requests",
                        "title": "Jóváhagyásra váró jelentkező",
                        "message": f"{p_name} jelentkezett a(z) {pb.trip.start_city} → {pb.trip.destination_city} utadra ({pb.seats_bookd} hely).",
                        "icon": "bi-person-plus-fill",
                        "time_str": pb.creatid_at.strftime('%m.%d. %H:%M') if pb.creatid_at else "Új"
                    })

            if unread_notifs_data:
                sig = ",".join(str(item["id"]) for item in unread_notifs_data)
                if session.get('seen_notif_sig') != sig:
                    show_popup = True
                    session['seen_notif_sig'] = sig
            else:
                session.pop('seen_notif_sig', None)
        except Exception:
            pending_count = 0
            unread_notifs_data = []
            show_popup = False

    return dict(
        pending_requests_count=pending_count,
        unread_notifications=unread_notifs_data,
        unread_notifications_count=len(unread_notifs_data),
        show_notification_popup=show_popup
    )

def format_date_hu(dt):
    if not dt:
        return "2026. október 30., péntek"
    return f"{dt.year}. {MONTHS_HU[dt.month]} {dt.day}., {DAYS_HU[dt.weekday()]}"

def format_duration_hu(minutes):
    minutes = max(1, int(round(minutes)))
    hrs = minutes // 60
    mins = minutes % 60
    if hrs > 0:
        return f"{hrs} óra {mins} perc" if mins > 0 else f"{hrs} óra"
    return f"{mins} perc"

CITY_COORDS = {
    "marosvásárhely": (46.5425, 24.5575),
    "kolozsvár": (46.7712, 23.6236),
    "brassó": (45.6579, 25.6012),
    "sepsiszentgyörgy": (45.8636, 25.7878),
    "székelyudvarhely": (46.3053, 25.2936),
    "csíkszereda": (46.3606, 25.8016),
    "nagyszeben": (45.7983, 24.1256),
    "barót": (46.0747, 25.6025),
    "farkaslaka": (46.3811, 25.2153),
    "kézdivásárhely": (46.0000, 26.1383),
    "gyergyószentmiklós": (46.7225, 25.6006)
}

ROUTE_CACHE = {}

def haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c

def calculate_route_info(f_lat, f_lng, t_lat, t_lng):
    key = (round(float(f_lat), 4), round(float(f_lng), 4), round(float(t_lat), 4), round(float(t_lng), 4))
    if key in ROUTE_CACHE:
        return ROUTE_CACHE[key]
    try:
        url = f"https://router.project-osrm.org/route/v1/driving/{key[1]},{key[0]};{key[3]},{key[2]}?overview=false"
        req = urllib.request.Request(url, headers={'User-Agent': 'RideWmyApp/1.0'})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode())
            if data.get('routes'):
                route = data['routes'][0]
                dur_mins = max(1, int(round(route['duration'] / 60)))
                dist_km = max(1, int(round(route['distance'] / 1000)))
                ROUTE_CACHE[key] = (dur_mins, dist_km)
                return dur_mins, dist_km
    except Exception:
        pass

    straight_km = haversine_km(key[0], key[1], key[2], key[3])
    dist_km = max(1, int(round(straight_km * 1.25)))
    dur_mins = max(5, int(round((dist_km / 65.0) * 60)))
    ROUTE_CACHE[key] = (dur_mins, dist_km)
    return dur_mins, dist_km

def get_trip_timing(trip):
    f_lat = float(trip.start_latitude) if trip.start_latitude else 46.5425
    f_lng = float(trip.start_longitude) if trip.start_longitude else 24.5575
    t_lat = float(trip.destination_latitude) if trip.destination_latitude else 46.7712
    t_lng = float(trip.destination_longitude) if trip.destination_longitude else 23.6236

    calc_mins, dist_km = calculate_route_info(f_lat, f_lng, t_lat, t_lng)

    if trip.departure_time and trip.estimated_arival_time and trip.estimated_arival_time > trip.departure_time:
        dur_mins = int((trip.estimated_arival_time - trip.departure_time).total_seconds() // 60)
        arrival_dt = trip.estimated_arival_time
    elif trip.departure_time:
        dur_mins = calc_mins
        arrival_dt = trip.departure_time + timedelta(minutes=dur_mins)
    else:
        dur_mins = calc_mins
        arrival_dt = None

    start_hour = trip.departure_time.strftime('%H:%M') if trip.departure_time else "08:00"
    end_hour = arrival_dt.strftime('%H:%M') if arrival_dt else "10:15"
    return start_hour, end_hour, format_duration_hu(dur_mins), f"{dist_km} km", dist_km

def get_city_coordinates(city_name):
    if not city_name:
        return 46.5425, 24.5575
    norm = city_name.strip().lower()
    if norm in CITY_COORDS:
        return CITY_COORDS[norm]
    try:
        url = f"https://nominatim.openstreetmap.org/search?format=json&q={urllib.parse.quote(city_name)}&countrycodes=ro&limit=1"
        req = urllib.request.Request(url, headers={'User-Agent': 'RideWmyApp/1.0'})
        with urllib.request.urlopen(req, timeout=3) as response:
            data = json.loads(response.read().decode())
            if data:
                return float(data[0]['lat']), float(data[0]['lon'])
    except Exception:
        pass
    return 46.5425, 24.5575

def get_rides_data_list(trips):
    rides_data = []
    rating_cache = {}
    for trip in trips:
        driver_name = trip.driver.full_name if hasattr(trip.driver, 'full_name') else getattr(trip.driver, 'name', 'Ismeretlen')
        if trip.driver_id not in rating_cache:
            _, _, badge_str = get_driver_rating_info(trip.driver_id)
            rating_cache[trip.driver_id] = badge_str
        start_hour, end_hour, duration_str, distance_str, _ = get_trip_timing(trip)
        rides_data.append({
            "id": trip.trip_id,
            "driver_id": trip.driver_id,
            "driver": driver_name,
            "rating": rating_cache[trip.driver_id],
            "from": trip.start_city if trip.start_city else "Kiindulás",
            "to": trip.destination_city if trip.destination_city else "Úticél",
            "fromLat": float(trip.start_latitude) if trip.start_latitude else 46.5425,
            "fromLng": float(trip.start_longitude) if trip.start_longitude else 24.5575,
            "toLat": float(trip.destination_latitude) if trip.destination_latitude else 46.7712,
            "toLng": float(trip.destination_longitude) if trip.destination_longitude else 23.6236,
            "price": f"{trip.price_per_seat:.2f} RON",
            "seats": f"{trip.available_seats} szabad hely",
            "startTime": trip.departure_time.strftime('%Y. %m. %d.') if trip.departure_time else "2026. 10. 25.",
            "startHour": start_hour,
            "endTime": end_hour,
            "duration": duration_str,
            "distance": distance_str,
            "car": f"{trip.car.brand} {trip.car.model}" if trip.car else "Volkswagen Golf"
        })
    return rides_data

# --- ÉRTESÍTÉSEK KEZELÉSE ---
@app.route('/notifications/read', methods=['POST'])
def mark_all_notifications_read():
    user_id = session.get('user_id')
    if user_id:
        Notification.query.filter_by(user_id=user_id, is_read=False).update({"is_read": True})
        db.session.commit()
        session.pop('seen_notif_sig', None)
    return jsonify({"status": "ok"})

@app.route('/notifications/read/<notif_id>', methods=['GET', 'POST'])
def read_single_notification(notif_id):
    user_id = session.get('user_id')
    if not user_id:
        if request.method == 'POST':
            return jsonify({"status": "unauthorized"}), 401
        return redirect(url_for('login'))

    if str(notif_id).isdigit():
        notif = db.session.get(Notification, int(notif_id))
        if notif and notif.user_id == user_id:
            notif.is_read = True
            db.session.commit()
            session.pop('seen_notif_sig', None)
            if request.method == 'POST':
                return jsonify({"status": "ok", "link": notif.link or "/profile"})
            return redirect(notif.link or url_for('home'))

    if request.method == 'POST':
        return jsonify({"status": "ok"})
    return redirect(url_for('home'))

# --- FŐOLDAL ---
@app.route('/')
@app.route('/home')
def home():
    now = datetime.now()
    trips_from_db = Trip.query.filter(
        Trip.available_seats > 0,
        or_(Trip.is_completed == False, Trip.is_completed.is_(None)),
        or_(Trip.departure_time.is_(None), Trip.departure_time > now)
    ).all()
    rides_data = get_rides_data_list(trips_from_db)
    random_rides = random.sample(rides_data, min(len(rides_data), 3)) if rides_data else []
    return render_template('home.html', rides=random_rides)

# --- UTAK KERESÉSE ---
@app.route('/search')
def search():
    now = datetime.now()
    from_query = request.args.get('from', '').strip()
    to_query = request.args.get('to', '').strip()
    date_query = request.args.get('date', '').strip()
    seats_query = request.args.get('seats', '').strip()
    
    query = Trip.query.filter(
        Trip.available_seats > 0,
        or_(Trip.is_completed == False, Trip.is_completed.is_(None)),
        or_(Trip.departure_time.is_(None), Trip.departure_time > now)
    )
    
    if from_query:
        query = query.filter(Trip.start_city.ilike(f"%{from_query}%"))
    if to_query:
        query = query.filter(Trip.destination_city.ilike(f"%{to_query}%"))
    if date_query:
        query = query.filter(db.func.date(Trip.departure_time) == date_query)
    if seats_query and seats_query.isdigit():
        query = query.filter(Trip.available_seats >= int(seats_query))
        
    trips_from_db = query.order_by(Trip.departure_time.asc()).all()
    rides_data = get_rides_data_list(trips_from_db)
    return render_template('index.html', rides=rides_data)

# --- PROFIL OLDAL ---
@app.route('/profile')
def profile():
    if 'user_id' not in session:
        flash("A profil megtekintéséhez kérjük, jelentkezz be!", "warning")
        return redirect(url_for('login'))

    current_user_id = session['user_id']
    user = db.session.get(User, current_user_id)
    if not user:
        session.clear()
        return redirect(url_for('login'))

    user_cars = Car.query.filter_by(owner_id=current_user_id).all()
    primary_car = user_cars[0] if user_cars else None

    avg_rating, review_count, _ = get_driver_rating_info(current_user_id)
    reviews_list = []
    driver_trips = Trip.query.filter_by(driver_id=current_user_id).all()
    try:
        driver_trip_ids = [t.trip_id for t in driver_trips]
        if driver_trip_ids:
            bookings_for_driver = Booking.query.filter(Booking.trip_id.in_(driver_trip_ids)).all()
            booking_map = {b.booking_id: b for b in bookings_for_driver}
            booking_ids = list(booking_map.keys())
            if booking_ids:
                user_reviews = Review.query.filter(Review.booking_id.in_(booking_ids)).all()
                user_reviews.sort(key=lambda x: getattr(x, 'reviuw_id', 0), reverse=True)
                for r in user_reviews:
                    reviewer = db.session.get(User, r.reviewer_id) if getattr(r, 'reviewer_id', None) else None
                    b_obj = booking_map.get(r.booking_id)
                    trip_label = ""
                    if b_obj and b_obj.trip:
                        trip_label = f"{b_obj.trip.start_city} → {b_obj.trip.destination_city}"
                    created_dt = getattr(r, 'created_at', None) or getattr(r, 'creatid_at', None)
                    reviews_list.append({
                        "reviewer_name": reviewer.full_name if reviewer else "Utas",
                        "rating": int(r.rating) if r.rating else 5,
                        "comment": (r.comment or "").strip(),
                        "trip_label": trip_label,
                        "date_str": created_dt.strftime('%Y. %m. %d.') if created_dt else ""
                    })
    except Exception:
        pass

    now = datetime.now()
    user_bookings = Booking.query.filter_by(pasinger_id=current_user_id).all()
    upcoming_bookings = []
    past_bookings = []

    for b in user_bookings:
        if not b.trip:
            continue
        t = b.trip
        start_hour, end_hour, _, distance_str, dist_km = get_trip_timing(t)
        price_per_seat = int(t.price_per_seat or 0)
        total_price = int((t.price_per_seat or 0) * (b.seats_bookd or 0))
        dep_ts = int(t.departure_time.timestamp()) if t.departure_time else 9999999999
        can_edit_booking = (not bool(t.is_completed)) and (not t.departure_time or (t.departure_time - now) > timedelta(hours=24))
        max_selectable_seats = (b.seats_bookd or 0) + (t.available_seats or 0)

        item = {
            "booking_id": b.booking_id,
            "trip_id": t.trip_id,
            "is_confirmed": bool(b.booking_status),
            "is_completed": bool(t.is_completed),
            "date_str": format_date_hu(t.departure_time),
            "start_hour": start_hour,
            "end_hour": end_hour,
            "from_city": t.start_city or "Kiindulás",
            "to_city": t.destination_city or "Úticél",
            "seats_booked": b.seats_bookd,
            "booked_seats": b.seats_bookd,
            "max_selectable_seats": max_selectable_seats,
            "can_edit_booking": can_edit_booking,
            "price_per_seat": price_per_seat,
            "total_price": total_price,
            "price_val": total_price,
            "distance_str": distance_str,
            "distance_km": dist_km,
            "dep_timestamp": dep_ts
        }
        if t.is_completed or (t.departure_time and t.departure_time < now):
            past_bookings.append(item)
        else:
            upcoming_bookings.append(item)

    my_trips = []
    pending_bookings = []

    for t in driver_trips:
        start_hour, end_hour, _, distance_str, dist_km = get_trip_timing(t)
        trip_bookings = Booking.query.filter_by(trip_id=t.trip_id).all()
        pending_count = 0
        confirmed_count = 0
        total_booked_seats = 0

        for tb in trip_bookings:
            passenger_user = db.session.get(User, tb.pasinger_id)
            if not passenger_user:
                continue
            total_booked_seats += (tb.seats_bookd or 0)
            if not tb.booking_status:
                pending_count += 1
                pending_bookings.append({
                    "booking_id": tb.booking_id,
                    "trip_id": t.trip_id,
                    "passenger_name": passenger_user.full_name,
                    "from_city": t.start_city or "Kiindulás",
                    "to_city": t.destination_city or "Úticél",
                    "date_str": format_date_hu(t.departure_time),
                    "start_hour": start_hour,
                    "seats": tb.seats_bookd,
                    "total_price": int((t.price_per_seat or 0) * tb.seats_bookd)
                })
            else:
                confirmed_count += 1

        dep_ts = int(t.departure_time.timestamp()) if t.departure_time else 9999999999
        has_started = bool(not t.departure_time or now >= t.departure_time)
        price_val = int(t.price_per_seat) if t.price_per_seat else 0

        my_trips.append({
            "trip_id": t.trip_id,
            "date_str": format_date_hu(t.departure_time),
            "start_hour": start_hour,
            "end_hour": end_hour,
            "from_city": t.start_city or "Kiindulás",
            "to_city": t.destination_city or "Úticél",
            "available_seats": t.available_seats,
            "booked_seats": total_booked_seats,
            "price_per_seat": price_val,
            "price_val": price_val,
            "distance_str": distance_str,
            "distance_km": dist_km,
            "dep_timestamp": dep_ts,
            "car_name": f"{t.car.brand} {t.car.model}" if t.car else "Nincs megadva",
            "pending_count": pending_count,
            "confirmed_count": confirmed_count,
            "is_completed": bool(t.is_completed),
            "has_started": has_started
        })

    upcoming_bookings.sort(key=lambda x: (x["dep_timestamp"], x["booking_id"]))
    past_bookings.sort(key=lambda x: (x["dep_timestamp"], x["booking_id"]))
    my_trips.sort(key=lambda x: (1 if x["is_completed"] else 0, x["dep_timestamp"], x["trip_id"]))

    phone_display = user.phone if user.phone else "Nincs megadva"

    return render_template(
        'profile.html',
        user=user,
        primary_car=primary_car,
        avg_rating=avg_rating,
        review_count=review_count,
        reviews_list=reviews_list,
        phone_display=phone_display,
        upcoming_bookings=upcoming_bookings,
        past_bookings=past_bookings,
        my_trips=my_trips,
        pending_bookings=pending_bookings
    )

@app.route('/profile/edit', methods=['POST'])
def edit_profile():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    current_user_id = session['user_id']
    user = db.session.get(User, current_user_id)
    if not user:
        session.clear()
        return redirect(url_for('login'))

    new_name = format_full_name(request.form.get('full_name', '').strip())
    new_phone = request.form.get('phone', '').strip()

    car_brand = request.form.get('car_brand', '').strip()
    car_model = request.form.get('car_model', '').strip()
    car_color = request.form.get('car_color', '').strip()
    car_plate = request.form.get('car_plate', '').strip().replace(" ", "").replace("-", "").upper()

    if car_plate and len(car_plate) > 7:
        flash("A rendszám maximum 7 karakter hosszú lehet (pl. MS05KAK)!", "danger")
        return redirect(url_for('profile'))

    if new_name:
        user.full_name = new_name
        session['user_name'] = new_name
    user.phone = new_phone if new_phone else None

    user_cars = Car.query.filter_by(owner_id=current_user_id).all()
    primary_car = user_cars[0] if user_cars else None

    if primary_car:
        if car_brand:
            primary_car.brand = car_brand
        if car_model:
            primary_car.model = car_model
        if car_color:
            primary_car.color = car_color
        if car_plate:
            primary_car.plate_num = car_plate
    elif any([car_brand, car_model, car_color, car_plate]):
        if not (car_brand and car_model and car_plate):
            flash("Új autó rögzítéséhez a márka, modell és rendszám megadása kötelező!", "warning")
            return redirect(url_for('profile'))
        new_car = Car(
            owner_id=current_user_id,
            brand=car_brand,
            model=car_model,
            color=car_color or "Ismeretlen",
            plate_num=car_plate,
            seats=4
        )
        db.session.add(new_car)

    try:
        db.session.commit()
        flash("Saját profil adatok sikeresen frissítve!", "success")
    except IntegrityError:
        db.session.rollback()
        flash("Hiba: Ez a rendszám már foglalt!", "danger")

    return redirect(url_for('profile'))

@app.route('/profile/delete', methods=['POST'])
def delete_profile():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    user = db.session.get(User, session['user_id'])
    if user:
        for b in user.bookings:
            if b.trip:
                b.trip.available_seats += b.seats_bookd
        db.session.delete(user)
        db.session.commit()

    session.clear()
    flash("A profilod és minden hozzá tartozó adat véglegesen törölve lett.", "info")
    return redirect(url_for('home'))

# --- UTAZÁS KEZELÉSE ---
@app.route('/manage-ride/<int:trip_id>', methods=['GET', 'POST'])
def manage_ride(trip_id):
    if 'user_id' not in session:
        flash("Az utazás kezeléséhez kérjük, jelentkezz be!", "warning")
        return redirect(url_for('login'))

    current_user_id = session['user_id']
    user = db.session.get(User, current_user_id)
    if not user:
        session.clear()
        return redirect(url_for('login'))

    trip = db.session.get(Trip, trip_id)
    if not trip or trip.driver_id != current_user_id:
        flash("Nincs jogosultságod ennek az utazásnak a kezeléséhez.", "danger")
        return redirect(url_for('profile'))

    now = datetime.now()
    is_more_than_24h = (not trip.departure_time) or ((trip.departure_time - now) > timedelta(hours=24))
    can_edit_datetime = (not bool(trip.is_completed)) and is_more_than_24h
    can_remove_passenger = (not bool(trip.is_completed)) and is_more_than_24h

    can_complete_trip = (not bool(trip.is_completed)) and (not trip.departure_time or now >= trip.departure_time)

    bookings = Booking.query.filter_by(trip_id=trip.trip_id).all()
    booked_seats_total = sum((b.seats_bookd or 0) for b in bookings if db.session.get(User, b.pasinger_id))
    total_seats = (trip.available_seats or 0) + booked_seats_total
    car_capacity = trip.car.seats if (trip.car and trip.car.seats) else 4
    max_passenger_seats = max(car_capacity, total_seats)
    max_available_seats = max(0, max_passenger_seats - booked_seats_total)

    if request.method == 'POST':
        if trip.is_completed:
            flash("A már befejezett utazás adatai nem módosíthatók.", "warning")
            return redirect(url_for('manage_ride', trip_id=trip.trip_id))

        old_dep = trip.departure_time
        old_price = float(trip.price_per_seat or 0)
        old_smoking = bool(trip.smoking_allowed)
        old_luggage = trip.luggage_size or 'small'
        old_pets = bool(trip.pets_allowed)

        dt_str = request.form.get('datetime', '').strip()
        seats_str = request.form.get('available_seats', '').strip()
        price_str = request.form.get('price_per_seat', '').strip()

        new_smoking = (request.form.get('smoking_allowed') == '1')
        new_luggage = request.form.get('luggage_size', 'small')
        if new_luggage not in ('small', 'medium', 'large'):
            new_luggage = 'small'
        new_pets = (request.form.get('pets_allowed') == '1')

        time_changed = False
        if dt_str:
            dep_dt = None
            for fmt in ('%Y-%m-%d %H:%M', '%Y-%m-%dT%H:%M'):
                try:
                    dep_dt = datetime.strptime(dt_str, fmt)
                    break
                except ValueError:
                    continue

            if dep_dt:
                if not can_edit_datetime:
                    if old_dep and dep_dt != old_dep:
                        flash("Indulás előtt 24 órával az indulási időpont már nem módosítható!", "warning")
                else:
                    if (dep_dt - now) <= timedelta(hours=24):
                        flash("Az új indulási időpontnak is legalább 24 órával későbbinek kell lennie!", "warning")
                    else:
                        if old_dep != dep_dt:
                            time_changed = True
                        trip.departure_time = dep_dt

        if trip.departure_time:
            f_lat = float(trip.start_latitude) if trip.start_latitude else 46.5425
            f_lng = float(trip.start_longitude) if trip.start_longitude else 24.5575
            t_lat = float(trip.destination_latitude) if trip.destination_latitude else 46.7712
            t_lng = float(trip.destination_longitude) if trip.destination_longitude else 23.6236
            dur_mins, _ = calculate_route_info(f_lat, f_lng, t_lat, t_lng)
            trip.estimated_arival_time = trip.departure_time + timedelta(minutes=dur_mins)

        if seats_str.isdigit():
            requested_seats = max(0, int(seats_str))
            if requested_seats > max_available_seats:
                requested_seats = max_available_seats
                flash(f"A szabad helyek száma nem haladhatja meg az autó szabad kapacitását ({max_available_seats} hely).", "warning")
            trip.available_seats = requested_seats

        try:
            if price_str:
                trip.price_per_seat = max(1.0, float(price_str))
        except ValueError:
            pass

        trip.smoking_allowed = new_smoking
        trip.luggage_size = new_luggage
        trip.pets_allowed = new_pets

        changes = []
        if time_changed and old_dep and trip.departure_time:
            changes.append(
                f"Indulási idő: {old_dep.strftime('%Y. %m. %d. %H:%M')} → {trip.departure_time.strftime('%Y. %m. %d. %H:%M')}"
            )
        if abs(float(trip.price_per_seat or 0) - old_price) > 0.01:
            changes.append(
                f"Ár: {int(round(old_price))} RON → {int(round(float(trip.price_per_seat)))} RON"
            )
        if new_smoking != old_smoking:
            old_s_txt = "Megengedett" if old_smoking else "Nem dohányzó"
            new_s_txt = "Megengedett" if new_smoking else "Nem dohányzó"
            changes.append(f"Dohányzás: {old_s_txt} → {new_s_txt}")
        if new_luggage != old_luggage:
            lug_labels = {"small": "Kisméretű", "medium": "Közepes", "large": "Nagyméretű"}
            changes.append(
                f"Csomagméret: {lug_labels.get(old_luggage, old_luggage)} → {lug_labels.get(new_luggage, new_luggage)}"
            )
        if new_pets != old_pets:
            old_p_txt = "Hozható" if old_pets else "Nem hozható"
            new_p_txt = "Hozható" if new_pets else "Nem hozható"
            changes.append(f"Kisállat: {old_p_txt} → {new_p_txt}")

        if changes:
            booked_users = {b.pasinger_id for b in trip.bookings if b.pasinger_id}
            details_text = " • ".join(changes)
            msg = f"A(z) {trip.start_city} → {trip.destination_city} utazás módosult ({details_text})."
            if len(msg) > 252:
                msg = msg[:249] + "..."
            for uid in booked_users:
                create_notification(
                    uid,
                    "Utazás adatai módosultak",
                    msg,
                    link=f"/ride/{trip.trip_id}",
                    icon="bi-pencil-square"
                )

        db.session.commit()
        flash("A módosítások sikeresen elmentve!", "success")
        return redirect(url_for('manage_ride', trip_id=trip.trip_id))

    passengers = []
    for b in bookings:
        passenger_user = db.session.get(User, b.pasinger_id)
        if not passenger_user:
            continue
        passengers.append({
            "booking_id": b.booking_id,
            "full_name": passenger_user.full_name,
            "phone": passenger_user.phone if passenger_user.phone else "Nincs megadva telefonszám",
            "seats": b.seats_bookd,
            "is_confirmed": bool(b.booking_status)
        })

    datetime_value = trip.departure_time.strftime('%Y-%m-%d %H:%M') if trip.departure_time else ""
    min_edit_datetime = (now + timedelta(hours=24)).strftime('%Y-%m-%d %H:%M')

    return render_template(
        'manage_ride.html',
        user=user,
        trip=trip,
        passengers=passengers,
        booked_seats_total=booked_seats_total,
        total_seats=total_seats,
        max_passenger_seats=max_passenger_seats,
        max_available_seats=max_available_seats,
        datetime_value=datetime_value,
        can_edit_datetime=can_edit_datetime,
        can_remove_passenger=can_remove_passenger,
        min_edit_datetime=min_edit_datetime,
        can_complete_trip=can_complete_trip
    )

# --- ÚT BEFEJEZÉSE ---
@app.route('/trip/<int:trip_id>/complete', methods=['POST'])
def complete_trip(trip_id):
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if 'user_id' not in session:
        if is_ajax:
            return jsonify({"status": "unauthorized"}), 401
        return redirect(url_for('login'))

    current_user_id = session['user_id']
    trip = db.session.get(Trip, trip_id)
    if not trip or trip.driver_id != current_user_id:
        if is_ajax:
            return jsonify({"status": "forbidden"}), 403
        flash("Nincs jogosultságod ehhez a művelethez.", "danger")
        return redirect(url_for('profile'))

    now = datetime.now()
    if trip.departure_time and now < trip.departure_time:
        if is_ajax:
            return jsonify({"status": "too_early", "message": "Az utazás még nem indult el!"}), 400
        flash("Az utazás még nem indult el, ezért még nem fejezhető be.", "warning")
        return redirect(url_for('manage_ride', trip_id=trip_id))

    if not trip.is_completed:
        trip.is_completed = True
        trip.completion_notified = True

        Notification.query.filter_by(
            user_id=current_user_id,
            trip_id=trip.trip_id,
            is_read=False
        ).update({"is_read": True})

        driver_user = db.session.get(User, current_user_id)
        driver_name = driver_user.full_name if driver_user else "a sofőrt"

        confirmed_bookings = Booking.query.filter_by(trip_id=trip.trip_id, booking_status=True).all()
        notified_passengers = set()
        for b in confirmed_bookings:
            if b.pasinger_id and b.pasinger_id not in notified_passengers:
                notified_passengers.add(b.pasinger_id)
                create_notification(
                    b.pasinger_id,
                    "Utazás befejezve – Értékeld a sofőrt!",
                    f"A(z) {trip.start_city} → {trip.destination_city} utazás véget ért. Ha szeretnéd, értékeld {driver_name} sofőrt!",
                    link=f"/reviews?trip_id={trip.trip_id}",
                    icon="bi-star-fill",
                    trip_id=trip.trip_id
                )

        db.session.commit()
        session.pop('seen_notif_sig', None)

    if is_ajax:
        return jsonify({"status": "ok", "message": "Az utazás befejezve, az utasok értesítést kaptak."})

    flash("Az utazást befejezettnek jelölted, az utasok pedig értesítést kaptak az értékelési lehetőségről!", "success")
    if request.form.get('redirect_to') == 'profile':
        return redirect(url_for('profile'))
    return redirect(url_for('manage_ride', trip_id=trip_id))

@app.route('/booking/<int:booking_id>/accept', methods=['POST'])
def accept_booking(booking_id):
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if 'user_id' not in session:
        if is_ajax:
            return jsonify({"status": "unauthorized"}), 401
        return redirect(url_for('login'))

    booking = db.session.get(Booking, booking_id)
    if booking and booking.trip and booking.trip.driver_id == session['user_id']:
        booking.booking_status = True
        Notification.query.filter_by(user_id=session['user_id'], booking_id=booking_id, is_read=False).update({"is_read": True})
        create_notification(
            booking.pasinger_id,
            "Foglalás elfogadva!",
            f"A sofőr elfogadta a jelentkezésedet a(z) {booking.trip.start_city} → {booking.trip.destination_city} utazásra ({booking.seats_bookd} hely).",
            link="/profile",
            icon="bi-check-circle-fill"
        )
        db.session.commit()
        session.pop('seen_notif_sig', None)
        if is_ajax:
            return jsonify({"status": "ok", "message": "Elfogadva"})
        flash("Az utas jelentkezését elfogadtad!", "success")
        if request.form.get('redirect_to') == 'profile':
            return redirect(url_for('profile'))
        return redirect(url_for('manage_ride', trip_id=booking.trip_id))

    if is_ajax:
        return jsonify({"status": "error"}), 400
    return redirect(url_for('profile'))

@app.route('/booking/<int:booking_id>/reject', methods=['POST'])
def reject_booking(booking_id):
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if 'user_id' not in session:
        if is_ajax:
            return jsonify({"status": "unauthorized"}), 401
        return redirect(url_for('login'))

    booking = db.session.get(Booking, booking_id)
    if booking and booking.trip and booking.trip.driver_id == session['user_id']:
        trip_id = booking.trip_id
        from_city = booking.trip.start_city
        to_city = booking.trip.destination_city
        passenger_id = booking.pasinger_id

        booking.trip.available_seats += booking.seats_bookd
        Notification.query.filter_by(user_id=session['user_id'], booking_id=booking_id, is_read=False).update({"is_read": True})
        db.session.delete(booking)
        create_notification(
            passenger_id,
            "Foglalás elutasítva",
            f"A sofőr sajnos elutasította a jelentkezésedet a(z) {from_city} → {to_city} utazásra.",
            link="/search",
            icon="bi-x-circle-fill"
        )
        db.session.commit()
        session.pop('seen_notif_sig', None)
        if is_ajax:
            return jsonify({"status": "ok", "message": "Elutasítva"})
        flash("Az utas jelentkezését elutasítottad, a hely újra elérhető.", "info")
        if request.form.get('redirect_to') == 'profile':
            return redirect(url_for('profile'))
        return redirect(url_for('manage_ride', trip_id=trip_id))

    if is_ajax:
        return jsonify({"status": "error"}), 400
    return redirect(url_for('profile'))

# --- UTAS ELTÁVOLÍTÁSA (24 ÓRÁS SZABÁLY) ---
@app.route('/booking/<int:booking_id>/remove', methods=['POST'])
def remove_passenger(booking_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))

    booking = db.session.get(Booking, booking_id)
    if booking and booking.trip and booking.trip.driver_id == session['user_id']:
        trip = booking.trip
        trip_id = trip.trip_id
        now = datetime.now()

        if trip.is_completed:
            flash("A már befejezett utazásról nem távolítható el utas.", "warning")
            return redirect(url_for('manage_ride', trip_id=trip_id))

        if trip.departure_time and (trip.departure_time - now) <= timedelta(hours=24):
            flash("Indulás előtt 24 órával az elfogadott utas már nem távolítható el az utazásról!", "warning")
            return redirect(url_for('manage_ride', trip_id=trip_id))

        from_city = trip.start_city
        to_city = trip.destination_city
        passenger_id = booking.pasinger_id

        trip.available_seats += booking.seats_bookd
        Notification.query.filter_by(user_id=session['user_id'], booking_id=booking_id, is_read=False).update({"is_read": True})
        db.session.delete(booking)
        create_notification(
            passenger_id,
            "Eltávolítva az utazásról",
            f"A sofőr eltávolított a(z) {from_city} → {to_city} utazásról.",
            link="/search",
            icon="bi-person-x-fill"
        )
        db.session.commit()
        session.pop('seen_notif_sig', None)
        flash("Az utast eltávolítottad az utazásról, a hely(ek) újra elérhetőek.", "info")
        return redirect(url_for('manage_ride', trip_id=trip_id))

    return redirect(url_for('profile'))

# --- FOGLALT HELYEK SZÁMÁNAK MÓDOSÍTÁSA (24 ÓRÁS SZABÁLY) ---
@app.route('/update-booking/<int:booking_id>', methods=['POST'])
def update_booking(booking_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))

    booking = db.session.get(Booking, booking_id)
    if not booking or booking.pasinger_id != session['user_id'] or not booking.trip:
        flash("A foglalás nem található.", "danger")
        return redirect(url_for('profile'))

    trip = booking.trip
    now = datetime.now()

    if trip.is_completed:
        flash("A már teljesített utazás foglalása nem módosítható.", "warning")
        return redirect(url_for('profile'))

    if trip.departure_time and (trip.departure_time - now) <= timedelta(hours=24):
        flash("Indulás előtt 24 órával a lefoglalt helyek száma már nem módosítható!", "warning")
        return redirect(url_for('profile'))

    seats_str = request.form.get('seats', '').strip()
    if not seats_str.isdigit():
        flash("Érvénytelen helyszám!", "danger")
        return redirect(url_for('profile'))

    new_seats = int(seats_str)
    old_seats = booking.seats_bookd or 0
    max_allowed = old_seats + (trip.available_seats or 0)

    if new_seats < 1 or new_seats > max_allowed:
        flash(f"A lefoglalt helyek száma 1 és {max_allowed} között lehet.", "warning")
        return redirect(url_for('profile'))

    if new_seats == old_seats:
        return redirect(url_for('profile'))

    diff = new_seats - old_seats
    trip.available_seats -= diff
    booking.seats_bookd = new_seats
    passenger_name = session.get('user_name', 'Egy utas')

    if diff > 0:
        was_confirmed = bool(booking.booking_status)
        booking.booking_status = False
        booking.creatid_at = now

        existing_notif = Notification.query.filter_by(
            user_id=trip.driver_id,
            booking_id=booking.booking_id,
            is_read=False
        ).first()

        notif_title = "Foglalás módosítva!"
        notif_msg = f"{passenger_name} módosította a foglalását ({old_seats} hely → {new_seats} hely) a(z) {trip.start_city} → {trip.destination_city} utadra."

        if existing_notif:
            existing_notif.title = notif_title
            existing_notif.message = notif_msg
            existing_notif.created_at = now
        else:
            create_notification(
                trip.driver_id,
                notif_title,
                notif_msg,
                link="/profile#pending-requests",
                icon="bi-person-plus-fill",
                booking_id=booking.booking_id
            )

        db.session.commit()
        session.pop('seen_notif_sig', None)
        if was_confirmed:
            flash(f"A foglalásod módosítva ({old_seats} → {new_seats} hely). A plusz hely(ek) miatt a sofőr ismételt jóváhagyására vár.", "success")
        else:
            flash(f"A foglalásod sikeresen módosítva ({old_seats} → {new_seats} hely)!", "success")
    else:
        existing_notif = Notification.query.filter_by(
            user_id=trip.driver_id,
            booking_id=booking.booking_id,
            is_read=False
        ).first()

        notif_msg = f"{passenger_name} csökkentette a lefoglalt helyek számát ({old_seats} hely → {new_seats} hely) a(z) {trip.start_city} → {trip.destination_city} utadon."
        if existing_notif:
            existing_notif.title = "Foglalás módosítva"
            existing_notif.message = notif_msg
            existing_notif.created_at = now
        else:
            target_link = f"/manage-ride/{trip.trip_id}" if booking.booking_status else "/profile#pending-requests"
            create_notification(
                trip.driver_id,
                "Foglalás módosítva",
                notif_msg,
                link=target_link,
                icon="bi-pencil-square",
                booking_id=booking.booking_id
            )

        db.session.commit()
        session.pop('seen_notif_sig', None)
        flash(f"A lefoglalt helyek száma sikeresen csökkentve ({old_seats} → {new_seats} hely)!", "success")

    return redirect(url_for('profile'))

@app.route('/cancel-booking/<int:booking_id>', methods=['POST'])
def cancel_booking(booking_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))

    booking = db.session.get(Booking, booking_id)
    if booking and booking.pasinger_id == session['user_id']:
        if booking.trip:
            booking.trip.available_seats += booking.seats_bookd
            Notification.query.filter_by(user_id=booking.trip.driver_id, booking_id=booking_id, is_read=False).update({"is_read": True})
            create_notification(
                booking.trip.driver_id,
                "Foglalás lemondva",
                f"{session.get('user_name', 'Egy utas')} lemondta a foglalását a(z) {booking.trip.start_city} → {booking.trip.destination_city} utadról.",
                link=f"/manage-ride/{booking.trip_id}",
                icon="bi-calendar-x-fill"
            )
        db.session.delete(booking)
        db.session.commit()
        flash("A foglalás sikeresen lemondva.", "info")

    return redirect(url_for('profile'))

@app.route('/delete-trip/<int:trip_id>', methods=['POST'])
def delete_trip(trip_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))

    trip = db.session.get(Trip, trip_id)
    if trip and trip.driver_id == session['user_id']:
        booked_users = {b.pasinger_id for b in trip.bookings if b.pasinger_id}
        for uid in booked_users:
            create_notification(
                uid,
                "Utazás törölve",
                f"A sofőr törölte a(z) {trip.start_city} → {trip.destination_city} meghirdetett utazást.",
                link="/search",
                icon="bi-exclamation-triangle-fill"
            )
        db.session.delete(trip)
        db.session.commit()
        flash("A meghirdetett utad törölve lett.", "info")

    return redirect(url_for('profile'))

# --- ÉRTÉKELÉSEK ---
@app.route('/reviews', methods=['GET', 'POST'])
def reviews():
    if 'user_id' not in session:
        flash("Értékelés írásához kérjük, jelentkezz be!", "warning")
        return redirect(url_for('login'))
        
    current_user_id = session['user_id']
    
    if request.method == 'POST':
        trip_id = request.form.get('trip_id')
        rating = request.form.get('rating', 5)
        comment = request.form.get('comment', '')
        
        booking = Booking.query.filter_by(trip_id=trip_id, pasinger_id=current_user_id).first()
        
        if not booking:
            booking = Booking(trip_id=trip_id, pasinger_id=current_user_id, seats_bookd=1, booking_status=True)
            db.session.add(booking)
            db.session.commit()
            
        new_review = Review(
            booking_id=booking.booking_id,
            reviewer_id=current_user_id,
            rating=int(rating),
            comment=comment
        )
        db.session.add(new_review)
        db.session.commit()
        flash("Köszönjük az értékelést!", "success")
        return redirect(url_for('home'))

    selected_trip_id = request.args.get('trip_id', type=int)
    user_bookings = Booking.query.filter_by(pasinger_id=current_user_id).all()
    trips_to_review = []
    seen_trip_ids = set()
    
    if user_bookings:
        for b in user_bookings:
            if b.trip and b.trip.trip_id not in seen_trip_ids:
                seen_trip_ids.add(b.trip.trip_id)
                driver_name = b.trip.driver.full_name if hasattr(b.trip.driver, 'full_name') else getattr(b.trip.driver, 'name', 'Sofőr')
                trips_to_review.append({
                    "trip_id": b.trip.trip_id,
                    "label": f"{b.trip.start_city} → {b.trip.destination_city} ({driver_name})"
                })

    if selected_trip_id and selected_trip_id not in seen_trip_ids:
        extra_trip = db.session.get(Trip, selected_trip_id)
        if extra_trip:
            seen_trip_ids.add(extra_trip.trip_id)
            driver_name = extra_trip.driver.full_name if hasattr(extra_trip.driver, 'full_name') else getattr(extra_trip.driver, 'name', 'Sofőr')
            trips_to_review.insert(0, {
                "trip_id": extra_trip.trip_id,
                "label": f"{extra_trip.start_city} → {extra_trip.destination_city} ({driver_name})"
            })

    if not trips_to_review:
        all_trips = Trip.query.all()
        for t in all_trips:
            driver_name = t.driver.full_name if hasattr(t.driver, 'full_name') else getattr(t.driver, 'name', 'Sofőr')
            trips_to_review.append({
                "trip_id": t.trip_id,
                "label": f"{t.start_city} → {t.destination_city} ({driver_name})"
            })

    return render_template('reviews.html', trips=trips_to_review, selected_trip_id=selected_trip_id)

# --- UTAZÁS RÉSZLETEI ---
@app.route('/ride/<int:trip_id>')
def ride_details(trip_id):
    trip = db.session.get(Trip, trip_id)
    if not trip:
        return redirect(url_for('search'))

    current_user_id = session.get('user_id')
    current_user = db.session.get(User, current_user_id) if current_user_id else None

    if trip.departure_time:
        formatted_date = f"{trip.departure_time.year}. {MONTHS_HU[trip.departure_time.month]} {trip.departure_time.day}."
    else:
        formatted_date = "2026. október 25."

    start_hour, end_hour, duration_str, distance_str, _ = get_trip_timing(trip)

    car_name = f"{trip.car.brand} {trip.car.model} - {trip.car.color}" if trip.car else "Volkswagen Passat - Ezüst"
    driver_name = trip.driver.full_name if hasattr(trip.driver, 'full_name') else getattr(trip.driver, 'name', 'Sofőr')
    _, _, driver_rating_badge = get_driver_rating_info(trip.driver_id)

    is_own_ride = bool(current_user_id and current_user_id == trip.driver_id)
    booking_state = "none"
    if current_user_id and not is_own_ride:
        user_booking = Booking.query.filter_by(
            trip_id=trip.trip_id,
            pasinger_id=current_user_id
        ).first()
        if user_booking:
            booking_state = "confirmed" if user_booking.booking_status else "pending"

    can_view_contact = (booking_state == "confirmed") or is_own_ride
    driver_phone = (trip.driver.phone or "Nincs megadva") if (can_view_contact and trip.driver) else None
    driver_email = (trip.driver.email or "Nincs megadva") if (can_view_contact and trip.driver) else None

    luggage_map = {
        'small': ("bi-bag", "Kisméretű csomagok"),
        'medium': ("bi-briefcase", "Közepes csomagok"),
        'large': ("bi-luggage", "Nagyméretű csomagok")
    }
    luggage_icon, luggage_label = luggage_map.get(trip.luggage_size or 'small', ("bi-bag", "Kisméretű csomagok"))

    ride_detail = {
        "id": trip.trip_id,
        "driver_id": trip.driver_id,
        "is_own_ride": is_own_ride,
        "is_logged_in": bool(current_user_id),
        "booking_state": booking_state,
        "can_view_contact": can_view_contact,
        "driver_phone": driver_phone,
        "driver_email": driver_email,
        "driver_name": driver_name,
        "rating": driver_rating_badge,
        "date_formatted": formatted_date,
        "from": trip.start_city if trip.start_city else "Kiindulás",
        "to": trip.destination_city if trip.destination_city else "Úticél",
        "from_lat": float(trip.start_latitude) if trip.start_latitude else 46.5425,
        "from_lng": float(trip.start_longitude) if trip.start_longitude else 24.5575,
        "to_lat": float(trip.destination_latitude) if trip.destination_latitude else 46.7712,
        "to_lng": float(trip.destination_longitude) if trip.destination_longitude else 23.6236,
        "start_hour": start_hour,
        "end_hour": end_hour,
        "duration": duration_str,
        "distance": distance_str,
        "car": car_name,
        "price_num": int(trip.price_per_seat),
        "available_seats": trip.available_seats,
        "is_completed": bool(trip.is_completed),
        "smoking_allowed": bool(trip.smoking_allowed),
        "luggage_icon": luggage_icon,
        "luggage_label": luggage_label,
        "pets_allowed": bool(trip.pets_allowed)
    }

    return render_template('ride_details.html', ride=ride_detail, user=current_user)

# --- FOGLALÁS VÉGREHAJTÁSA (EGY UTAS = EGY FOGLALÁS REKORD) ---
@app.route('/book-ride', methods=['POST'])
def book_ride():
    if 'user_id' not in session:
        flash("Foglaláshoz kérjük, jelentkezz be!", "warning")
        return redirect(url_for('login'))

    trip_id = int(request.form.get('trip_id'))
    seats_requested = max(1, int(request.form.get('seats', 1)))
    passenger_id = session['user_id']

    trip = db.session.get(Trip, trip_id)
    if not trip:
        return redirect(url_for('search'))

    if trip.driver_id == passenger_id:
        flash("A saját meghirdetett utadat nem foglalhatod le!", "warning")
        return redirect(url_for('manage_ride', trip_id=trip_id))

    if trip.is_completed or (trip.departure_time and trip.departure_time <= datetime.now()):
        flash("Erre az utazásra már nem lehet foglalni.", "warning")
        return redirect(url_for('ride_details', trip_id=trip_id))

    if trip.available_seats >= seats_requested:
        trip.available_seats -= seats_requested

        existing_booking = Booking.query.filter_by(
            trip_id=trip.trip_id,
            pasinger_id=passenger_id
        ).first()

        passenger_name = session.get('user_name', 'Egy utas')

        if existing_booking:
            old_seats = existing_booking.seats_bookd or 0
            new_total_seats = old_seats + seats_requested
            existing_booking.seats_bookd = new_total_seats
            existing_booking.booking_status = False
            existing_booking.creatid_at = datetime.now()

            existing_notif = Notification.query.filter_by(
                user_id=trip.driver_id,
                booking_id=existing_booking.booking_id,
                is_read=False
            ).first()

            notif_title = "Foglalás módosítva!"
            notif_msg = f"{passenger_name} további {seats_requested} helyet foglalt a(z) {trip.start_city} → {trip.destination_city} utadra (összesen {new_total_seats} hely)."

            if existing_notif:
                existing_notif.title = notif_title
                existing_notif.message = notif_msg
                existing_notif.created_at = datetime.now()
            else:
                create_notification(
                    trip.driver_id,
                    notif_title,
                    notif_msg,
                    link="/profile#pending-requests",
                    icon="bi-person-plus-fill",
                    booking_id=existing_booking.booking_id
                )

            db.session.commit()
            flash(f"A foglalásod frissítve lett (összesen {new_total_seats} hely)! A sofőr jóváhagyása után válik megerősítetté.", "success")
        else:
            booking = Booking(
                trip_id=trip.trip_id,
                pasinger_id=passenger_id,
                seats_bookd=seats_requested,
                booking_status=False
            )
            db.session.add(booking)
            db.session.flush()
            create_notification(
                trip.driver_id,
                "Új jelentkező!",
                f"{passenger_name} jelentkezett a(z) {trip.start_city} → {trip.destination_city} utadra ({seats_requested} hely).",
                link="/profile#pending-requests",
                icon="bi-person-plus-fill",
                booking_id=booking.booking_id
            )
            db.session.commit()
            flash("Foglalási igény elküldve! A sofőr jóváhagyása után válik megerősítetté.", "success")
    else:
        flash("Nincs elegendő szabad hely erre az útra.", "danger")
    
    return redirect(url_for('ride_details', trip_id=trip_id))

# --- ÚT MEGHIRDETÉSE ---
@app.route('/create-ride', methods=['GET', 'POST'])
def create_ride():
    if 'user_id' not in session:
        flash("Út meghirdetéséhez kérjük, jelentkezz be!", "warning")
        return redirect(url_for('login'))

    current_user_id = session['user_id']
    user = db.session.get(User, current_user_id)
    if not user:
        session.clear()
        flash("A munkamenet lejárt, kérjük jelentkezz be újra!", "warning")
        return redirect(url_for('login'))

    user_cars = Car.query.filter_by(owner_id=current_user_id).all()

    if request.method == 'POST':
        from_city = request.form.get('from', 'Marosvásárhely').strip()
        to_city = request.form.get('to', 'Kolozsvár').strip()
        departure_time_str = request.form.get('datetime')
        seats = request.form.get('seats')
        price = request.form.get('price')
        car_option = request.form.get('car_id')
        duration_raw = request.form.get('duration_minutes', '').strip()

        smoking_allowed = (request.form.get('smoking_allowed') == '1')
        luggage_size = request.form.get('luggage_size', 'small')
        if luggage_size not in ('small', 'medium', 'large'):
            luggage_size = 'small'
        pets_allowed = (request.form.get('pets_allowed') == '1')

        from_lat_raw = request.form.get('from_lat')
        from_lng_raw = request.form.get('from_lng')
        to_lat_raw = request.form.get('to_lat')
        to_lng_raw = request.form.get('to_lng')

        if from_lat_raw and from_lng_raw:
            f_lat, f_lng = float(from_lat_raw), float(from_lng_raw)
        else:
            f_lat, f_lng = get_city_coordinates(from_city)

        if to_lat_raw and to_lng_raw:
            t_lat, t_lng = float(to_lat_raw), float(to_lng_raw)
        else:
            t_lat, t_lng = get_city_coordinates(to_city)

        if not departure_time_str or not departure_time_str.strip():
            flash("Kérjük, válassz ki egy indulási dátumot és időpontot!", "danger")
            return render_template('create_ride.html', cars=user_cars)

        try:
            dep_datetime = datetime.strptime(departure_time_str, '%Y-%m-%dT%H:%M')
        except (ValueError, TypeError):
            try:
                dep_datetime = datetime.strptime(departure_time_str, '%Y-%m-%d %H:%M')
            except (ValueError, TypeError):
                flash("Érvénytelen dátum formátum!", "danger")
                return render_template('create_ride.html', cars=user_cars)

        if duration_raw.isdigit() and int(duration_raw) > 0:
            dur_mins = int(duration_raw)
        else:
            dur_mins, _ = calculate_route_info(f_lat, f_lng, t_lat, t_lng)

        est_arrival_datetime = dep_datetime + timedelta(minutes=dur_mins)

        if car_option == 'new' or not user_cars:
            brand = request.form.get('new_brand', '').strip() or 'Egyedi'
            model = request.form.get('new_model', '').strip() or 'Model'
            color = request.form.get('new_color', '').strip() or 'Fekete'
            raw_plate = request.form.get('new_plate_num', '').strip()
            plate_num = raw_plate.replace(" ", "").replace("-", "").upper()

            if not plate_num:
                flash("Kérjük, add meg az autó rendszámát!", "danger")
                return render_template('create_ride.html', cars=user_cars)

            if len(plate_num) > 7:
                flash("A rendszám maximum 7 karakter hosszú lehet (pl. HR05XYZ)!", "danger")
                return render_template('create_ride.html', cars=user_cars)

            existing_car = Car.query.filter_by(plate_num=plate_num).first()

            if existing_car:
                car_id = existing_car.car_id
            else:
                new_car = Car(
                    owner_id=current_user_id,
                    brand=brand,
                    model=model,
                    color=color,
                    plate_num=plate_num,
                    seats=int(seats) if (seats and seats.isdigit()) else 4
                )
                try:
                    db.session.add(new_car)
                    db.session.commit()
                    car_id = new_car.car_id
                except IntegrityError:
                    db.session.rollback()
                    fallback_car = Car.query.filter_by(plate_num=plate_num).first()
                    if fallback_car:
                        car_id = fallback_car.car_id
                    else:
                        flash("Hiba történt az autó rögzítésekor.", "danger")
                        return render_template('create_ride.html', cars=user_cars)
        else:
            car_id = int(car_option)

        new_trip = Trip(
            driver_id=current_user_id,
            car_id=car_id,
            start_city=from_city,
            destination_city=to_city,
            start_latitude=f_lat,
            start_longitude=f_lng,
            destination_latitude=t_lat,
            destination_longitude=t_lng,
            departure_time=dep_datetime,
            estimated_arival_time=est_arrival_datetime,
            price_per_seat=float(price) if price else 0.0,
            available_seats=int(seats) if (seats and seats.isdigit()) else 1,
            smoking_allowed=smoking_allowed,
            luggage_size=luggage_size,
            pets_allowed=pets_allowed,
            is_completed=False,
            completion_notified=False
        )
        db.session.add(new_trip)
        db.session.commit()

        flash("Az utad sikeresen meghirdettük!", "success")
        return redirect(url_for('search'))

    return render_template('create_ride.html', cars=user_cars)

# --- BEJELENTKEZÉS ---
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '')

        user = User.query.filter_by(email=email).first()

        is_valid = False
        if user:
            is_valid = user.check_password(password)

        if user and is_valid:
            session['user_id'] = user.user_id
            session['user_name'] = user.full_name
            session.pop('seen_notif_sig', None)
            flash("Sikeres bejelentkezés!", "success")
            return redirect(url_for('home'))
        else:
            flash("Hibás e-mail cím vagy jelszó!", "danger")

    return render_template('login.html')

# --- ELFELEJTETT JELSZÓ (BIZTONSÁGI KÉRDÉS ALAPÚ) ---
@app.route('/forgot-password/question', methods=['POST'])
def forgot_password_question():
    data = request.get_json(silent=True) or request.form
    email = (data.get('email') or '').strip()

    if not email:
        return jsonify({"status": "error", "message": "Kérjük, add meg az e-mail címedet!"}), 400

    user = User.query.filter_by(email=email).first()
    if not user:
        return jsonify({"status": "error", "message": "Ezzel az e-mail címmel nem található regisztrált fiók."}), 404

    if not user.security_question or not user.security_answer_hash:
        return jsonify({
            "status": "error",
            "message": "Ehhez a korábban létrehozott fiókhoz nincs beállítva biztonsági kérdés."
        }), 400

    return jsonify({
        "status": "ok",
        "email": user.email,
        "security_question": user.security_question
    })

@app.route('/forgot-password/reset', methods=['POST'])
def forgot_password_reset():
    data = request.get_json(silent=True) or request.form
    email = (data.get('email') or '').strip()
    security_answer = data.get('security_answer') or ''
    new_password = data.get('new_password') or ''
    confirm_password = data.get('confirm_password') or ''

    if not email or not security_answer or not new_password:
        return jsonify({"status": "error", "message": "Minden mező kitöltése kötelező!"}), 400

    user = User.query.filter_by(email=email).first()
    if not user:
        return jsonify({"status": "error", "message": "A felhasználói fiók nem található."}), 404

    if not user.check_security_answer(security_answer):
        return jsonify({"status": "error", "message": "Hibás biztonsági válasz! Próbáld újra."}), 400

    if new_password != confirm_password:
        return jsonify({"status": "error", "message": "A két megadott új jelszó nem egyezik!"}), 400

    is_strong, err_msg = validate_password_strength(new_password)
    if not is_strong:
        return jsonify({"status": "error", "message": err_msg}), 400

    user.set_password(new_password)
    db.session.commit()

    return jsonify({
        "status": "ok",
        "email": user.email,
        "message": "A jelszavad sikeresen frissítve lett! Most már bejelentkezhetsz az új jelszóval."
    })

# --- REGISZTRÁCIÓ ---
@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        full_name = format_full_name(request.form.get('full_name', '').strip())
        email = request.form.get('email', '').strip()
        phone = request.form.get('phone', '').strip() or None
        password = request.form.get('password', '')
        security_question = request.form.get('security_question', '').strip()
        security_answer = request.form.get('security_answer', '').strip()

        if not full_name or not email or not password or not security_question or not security_answer:
            flash("Minden kötelező mezőt (beleértve a biztonsági kérdést és választ is) ki kell tölteni!", "danger")
            return render_template('register.html')

        is_strong, err_msg = validate_password_strength(password)
        if not is_strong:
            flash(err_msg, "danger")
            return render_template('register.html')

        existing_user = User.query.filter_by(email=email).first()
        if existing_user:
            flash("Ezzel az e-mail címmel már létezik fiók!", "warning")
            return render_template('register.html')

        new_user = User(
            full_name=full_name,
            email=email,
            password_hash=password,
            phone=phone,
            security_question=security_question,
            security_answer=security_answer
        )

        db.session.add(new_user)
        db.session.commit()

        session['user_id'] = new_user.user_id
        session['user_name'] = new_user.full_name
        flash("Sikeres regisztráció! Üdvözlünk a RIDEWMY-n!", "success")
        return redirect(url_for('home'))

    return render_template('register.html')

# --- KIJELENTKEZÉS ---
@app.route('/logout')
def logout():
    session.clear()
    flash("Sikeresen kijelentkeztél.", "info")
    return redirect(url_for('login'))

if __name__ == '__main__':
    app.run(debug=True)