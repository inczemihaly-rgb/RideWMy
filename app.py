# =========================================================================
# FÁJL: app.py — RIDEWMY TELEKOCSI ALKALMAZÁS BACKEND LOGIKA (FLASK)
# CTRL+F KERESŐSZAVAK A GYORS NAVIGÁCIÓHOZ:
#   [APP: INICIALIZÁLÁS ÉS CSRF VÉDELEM]          - Flask beállítások, MySQL, CSRF ellenőrzés
#   [MODELL ÉS KONSTANSOK: CITYSTAT ÉS MEGYÉK]    - Település-statisztika tábla, magyar hónapok/megyék
#   [SEGÉD: SZÖVEG, MEGYE ÉS TÁVOLSÁG SZÁMÍTÁS]   - Névformázás, ékezetmentesítés, Haversine távolság
#   [ADATBÁZIS: SÉMA FRISSÍTÉS ÉS SZINKRONIZÁLÁS] - Automatikus ALTER TABLE és város-szinkronizáció
#   [SEGÉD: VALIDÁCIÓ, ÉRTESÍTÉSEK ÉS ÉRTÉKELÉSEK]- Jelszóerősség, értesítések, sofőr értékelések
#   [GEOCODING: TELEPÜLÉSKERESŐ ÉS ÚTVONALTERVEZŐ]- Open-Meteo/Photon API, /api/cities, OSRM útvonalak
#   [ÚTVONAL: ÉRTESÍTÉSEK, FŐOLDAL ÉS KERESÉS]    - /notifications/read, /, /home, /search
#   [ÚTVONAL: PROFIL ÉS AUTÓ KEZELÉS]            - /profile, /profile/edit, /profile/delete
#   [ÚTVONAL: UTAZÁS KEZELÉSE ÉS BEFEJEZÉSE]      - /manage-ride/<id>, /trip/<id>/complete
#   [ÚTVONAL: FOGLALÁSOK KEZELÉSE]                - /booking/accept, /reject, /remove, /update, /cancel
#   [ÚTVONAL: ÉRTÉKELÉSEK ÉS UTAZÁS RÉSZLETEI]    - /reviews, /ride/<id>, /book-ride
#   [ÚTVONAL: ÚT MEGHIRDETÉSE]                    - /create-ride
#   [ÚTVONAL: HITELESÍTÉS ÉS JELSZÓ-VISSZAÁLLÍTÁS]- /login, /forgot-password/*, /register, /logout
# =========================================================================

# [APP: INICIALIZÁLÁS ÉS CSRF VÉDELEM]
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import random
import re
import secrets
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from flask import Flask, render_template, request, redirect, url_for, flash, session, jsonify, abort
from sqlalchemy import inspect, text, or_, func
from sqlalchemy.exc import IntegrityError
from models import db, User, Car, Trip, Booking, Review, Notification

app = Flask(__name__)
app.secret_key = 'ridewmy_super_secret_key'

# XAMPP MySQL kapcsolódás
app.config['SQLALCHEMY_DATABASE_URI'] = 'mysql+pymysql://root:@localhost/ridewmy'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db.init_app(app)

# Párhuzamos szálkezelő külső geokódoló és OSRM útvonal-lekérdezésekhez
GEOCODE_EXECUTOR = ThreadPoolExecutor(max_workers=10)


def get_csrf_token():
    """Munkamenethez kötött CSRF token generálása vagy lekérése."""
    token = session.get('_csrf_token')
    if not token:
        token = secrets.token_hex(32)
        session['_csrf_token'] = token
    return token


app.jinja_env.globals['csrf_token'] = get_csrf_token


@app.before_request
def protect_csrf():
    """Minden módosító HTTP kérés (POST, PUT, DELETE, PATCH) CSRF tokenjének ellenőrzése."""
    if request.method in ('POST', 'PUT', 'DELETE', 'PATCH'):
        if request.endpoint == 'api_track_city':
            return
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return

        expected_token = session.get('_csrf_token')
        submitted_token = (
            request.form.get('csrf_token')
            or request.headers.get('X-CSRFToken')
            or request.headers.get('X-CSRF-Token')
        )
        if not expected_token or not submitted_token or not secrets.compare_digest(expected_token, submitted_token):
            abort(400, description="Érvénytelen vagy lejárt biztonsági token (CSRF). Frissítsd az oldalt és próbáld újra!")


# [MODELL ÉS KONSTANSOK: CITYSTAT ÉS MEGYÉK]
class CityStat(db.Model):
    """Települések kétnyelvű neveit, koordinátáit és népszerűségi mutatóit tároló gyorsítótár tábla."""
    __tablename__ = 'city_stats'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(150), nullable=False)
    name_hu = db.Column(db.String(150), nullable=True)
    norm_name = db.Column(db.String(150), nullable=False, index=True)
    norm_county = db.Column(db.String(100), nullable=True, index=True)
    aliases = db.Column(db.Text, nullable=True)
    subtitle = db.Column(db.String(150), default='Románia')
    lat = db.Column(db.Float, nullable=False)
    lng = db.Column(db.Float, nullable=False)
    importance = db.Column(db.Integer, default=0)
    use_count = db.Column(db.Integer, default=0)
    search_count = db.Column(db.Integer, default=0)


DAYS_HU = ["hétfő", "kedd", "szerda", "csütörtök", "péntek", "szombat", "vasárnap"]
MONTHS_HU = ["", "január", "február", "március", "április", "május", "június",
             "július", "augusztus", "szeptember", "október", "november", "december"]

# Román megyenevek egységes magyar elnevezésre fordítása
COUNTY_TO_HU = {
    "alba": "Fehér megye",
    "feher": "Fehér megye",
    "arad": "Arad megye",
    "arges": "Argeș megye",
    "bacau": "Bákó megye",
    "bako": "Bákó megye",
    "bihor": "Bihar megye",
    "bihar": "Bihar megye",
    "bistrita-nasaud": "Beszterce-Naszód megye",
    "bistrita nasaud": "Beszterce-Naszód megye",
    "beszterce-naszod": "Beszterce-Naszód megye",
    "beszterce naszod": "Beszterce-Naszód megye",
    "botosani": "Botoșani megye",
    "brasov": "Brassó megye",
    "brasso": "Brassó megye",
    "braila": "Brăila megye",
    "bucuresti": "Bukarest",
    "bukarest": "Bukarest",
    "bucharest": "Bukarest",
    "buzau": "Buzău megye",
    "buza": "Buzău megye",
    "caras-severin": "Krassó-Szörény megye",
    "caras severin": "Krassó-Szörény megye",
    "krasso-szoreny": "Krassó-Szörény megye",
    "krasso szoreny": "Krassó-Szörény megye",
    "calarasi": "Călărași megye",
    "cluj": "Kolozs megye",
    "kolozs": "Kolozs megye",
    "constanta": "Konstanca megye",
    "konstanca": "Konstanca megye",
    "covasna": "Kovászna megye",
    "kovaszna": "Kovászna megye",
    "dambovita": "Dâmbovița megye",
    "dolj": "Dolj megye",
    "galati": "Galac megye",
    "galac": "Galac megye",
    "giurgiu": "Giurgiu megye",
    "gorj": "Gorj megye",
    "harghita": "Hargita megye",
    "hargita": "Hargita megye",
    "hunedoara": "Hunyad megye",
    "hunyad": "Hunyad megye",
    "ialomita": "Ialomița megye",
    "iasi": "Iași megye",
    "jasi": "Iași megye",
    "ilfov": "Ilfov megye",
    "maramures": "Máramaros megye",
    "maramaros": "Máramaros megye",
    "mehedinti": "Mehedinți megye",
    "mures": "Maros megye",
    "maros": "Maros megye",
    "neamt": "Neamț megye",
    "olt": "Olt megye",
    "prahova": "Prahova megye",
    "satu mare": "Szatmár megye",
    "szatmar": "Szatmár megye",
    "salaj": "Szilágy megye",
    "szilagy": "Szilágy megye",
    "sibiu": "Szeben megye",
    "szeben": "Szeben megye",
    "suceava": "Suceava megye",
    "teleorman": "Teleorman megye",
    "timis": "Temes megye",
    "temes": "Temes megye",
    "tulcea": "Tulcea megye",
    "vaslui": "Vaslui megye",
    "valcea": "Vâlcea megye",
    "vrancea": "Vrancea megye",
}


# [SEGÉD: SZÖVEG, MEGYE ÉS TÁVOLSÁG SZÁMÍTÁS]
def format_price_ron(val):
    """Formázza az árat: egész szám esetén tizedesjegy nélkül, különben legfeljebb 2 tizedessel."""
    try:
        num = round(float(val or 0), 2)
    except (TypeError, ValueError):
        return "0"
    if num.is_integer():
        return str(int(num))
    return f"{num:.2f}"


def normalize_city_key(text_val):
    """Ékezetek és speciális román/magyar karakterek eltávolítása a keresési kulcshoz."""
    if not text_val:
        return ""
    s = unicodedata.normalize('NFD', str(text_val))
    s = ''.join(ch for ch in s if unicodedata.category(ch) != 'Mn')
    s = s.replace('ț', 't').replace('Ț', 't').replace('ș', 's').replace('Ș', 's')
    return re.sub(r'\s+', ' ', s.lower().strip())


def compact_city_key(text_val):
    return re.sub(r'[\s\-]+', '', normalize_city_key(text_val))


def clean_county_label(raw_sub):
    """Megyenév tisztítása ('Județul' előtag levágása és magyarosítás)."""
    if not raw_sub:
        return "Románia"
    s = re.sub(r'^(Județul|Judetul|Municipiul)\s+', '', str(raw_sub).strip(), flags=re.IGNORECASE)
    s_no_megye = re.sub(r'\s+megye$', '', s, flags=re.IGNORECASE).strip()
    if not s_no_megye:
        return "Románia"
    norm = normalize_city_key(s_no_megye)
    if norm in ("", "romania"):
        return "Románia"
    if norm in COUNTY_TO_HU:
        return COUNTY_TO_HU[norm]
    if s.lower().endswith("megye"):
        return s
    return f"{s_no_megye} megye"


def normalize_county_key(raw_sub):
    cleaned = clean_county_label(raw_sub)
    s = re.sub(r'\s+megye$', '', cleaned, flags=re.IGNORECASE).strip()
    norm = normalize_city_key(s)
    return "" if norm in ("", "romania") else norm


def has_hungarian_diacritics(name_str):
    if not name_str:
        return False
    return any(ch in name_str for ch in "áéíóöőúüűÁÉÍÓÖŐÚÜŰ")


def has_romanian_diacritics(name_str):
    if not name_str:
        return False
    return any(ch in name_str for ch in "ăâîșțĂÂÎȘȚşţŞŢ")


def merge_aliases(existing_aliases_str, new_names):
    """Összefűzi és '|token|' formátumban rendezi egy város összes névváltozatát."""
    tokens = set()
    if existing_aliases_str:
        for part in existing_aliases_str.split('|'):
            p = normalize_city_key(part)
            if p:
                tokens.add(p)
                c = compact_city_key(p)
                if c:
                    tokens.add(c)
    for raw in new_names:
        if not raw:
            continue
        for piece in re.split(r'[;,/()]', str(raw)):
            p = normalize_city_key(piece)
            if p and len(p) >= 2:
                tokens.add(p)
                c = compact_city_key(p)
                if c and len(c) >= 2:
                    tokens.add(c)
    if not tokens:
        return None
    return '|' + '|'.join(sorted(tokens)) + '|'


def haversine_km(lat1, lon1, lat2, lon2):
    """Két GPS koordináta közötti légvonalbeli távolság kiszámítása kilométerben."""
    R = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c


def find_existing_city_record(norm_name, county_label, lat=None, lng=None, alt_norm_names=None):
    """Megkeresi az adatbázisban már létező településrekordot név, alias, megye vagy GPS közelség alapján."""
    lookup_norms = {n for n in ([norm_name] + list(alt_norm_names or [])) if n}
    if not lookup_norms:
        return None

    filters = [CityStat.norm_name.in_(list(lookup_norms))]
    for n in lookup_norms:
        filters.append(CityStat.aliases.like(f"%|{n}|%"))

    candidates = CityStat.query.filter(or_(*filters)).all()
    if not candidates:
        return None

    candidates.sort(
        key=lambda c: (
            1 if (c.name_hu and normalize_city_key(c.name_hu) != c.norm_name) else 0,
            1 if normalize_county_key(c.subtitle) else 0,
            c.importance or 0,
            c.use_count or 0
        ),
        reverse=True
    )

    target_county = normalize_county_key(county_label)

    if lat is not None and lng is not None:
        for c in candidates:
            if haversine_km(float(lat), float(lng), float(c.lat), float(c.lng)) <= 12.0:
                return c

    if target_county:
        for c in candidates:
            c_county = c.norm_county or normalize_county_key(c.subtitle)
            if c_county == target_county:
                return c
        for c in candidates:
            c_county = c.norm_county or normalize_county_key(c.subtitle)
            if not c_county:
                return c
        return None

    return candidates[0]


# [ADATBÁZIS: SÉMA FRISSÍTÉS ÉS SZINKRONIZÁLÁS]
def ensure_schema_updates():
    """Induláskor ellenőrzi és szükség esetén bővíti a meglévő MySQL táblák oszlopait."""
    try:
        inspector = inspect(db.engine)
        tables = inspector.get_table_names()
        with db.engine.begin() as conn:
            if 'city_stats' in tables:
                cs_cols = [col['name'] for col in inspector.get_columns('city_stats')]
                if 'aliases' not in cs_cols:
                    conn.execute(text("ALTER TABLE city_stats ADD COLUMN aliases TEXT NULL"))
                if 'name_hu' not in cs_cols:
                    conn.execute(text("ALTER TABLE city_stats ADD COLUMN name_hu VARCHAR(150) NULL"))
                if 'importance' not in cs_cols:
                    conn.execute(text("ALTER TABLE city_stats ADD COLUMN importance INT DEFAULT 0"))
                if 'norm_county' not in cs_cols:
                    conn.execute(text("ALTER TABLE city_stats ADD COLUMN norm_county VARCHAR(100) NULL"))

                has_non_unique_norm_idx = False
                for idx in inspector.get_indexes('city_stats'):
                    cols = idx.get('column_names') or []
                    if cols == ['norm_name']:
                        if idx.get('unique'):
                            conn.execute(text(f"ALTER TABLE city_stats DROP INDEX `{idx['name']}`"))
                        else:
                            has_non_unique_norm_idx = True
                for uq in inspector.get_unique_constraints('city_stats'):
                    if (uq.get('column_names') or []) == ['norm_name']:
                        conn.execute(text(f"ALTER TABLE city_stats DROP INDEX `{uq['name']}`"))
                if not has_non_unique_norm_idx:
                    try:
                        conn.execute(text("CREATE INDEX idx_city_stats_norm_name ON city_stats (norm_name)"))
                    except Exception:
                        pass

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


def cleanup_and_sync_city_stats():
    """Egységesíti a magyar/román városneveket, összevonja a duplikátumokat és szinkronizál az utakkal."""
    try:
        all_rows = CityStat.query.all()
        for r in all_rows:
            cleaned_sub = clean_county_label(r.subtitle)
            if r.subtitle != cleaned_sub:
                r.subtitle = cleaned_sub
            nc = normalize_county_key(cleaned_sub)
            if r.norm_county != nc:
                r.norm_county = nc

            if r.name_hu and normalize_city_key(r.name_hu) != normalize_city_key(r.name):
                if has_romanian_diacritics(r.name) and not has_romanian_diacritics(r.name_hu):
                    ro_val, hu_val = r.name, r.name_hu
                    r.name = hu_val
                    r.name_hu = ro_val
                    r.norm_name = normalize_city_key(hu_val)
                elif has_hungarian_diacritics(r.name_hu) and not has_hungarian_diacritics(r.name):
                    ro_val, hu_val = r.name, r.name_hu
                    r.name = hu_val
                    r.name_hu = ro_val
                    r.norm_name = normalize_city_key(hu_val)
                elif not has_hungarian_diacritics(r.name) and not has_romanian_diacritics(r.name_hu):
                    if any(w in r.name.lower() for w in ('targu', 'cluj', 'sfantu', 'miercurea', 'odorheiu', 'bucuresti', 'baia', 'satu', 'alba')):
                        ro_val, hu_val = r.name, r.name_hu
                        r.name = hu_val
                        r.name_hu = ro_val
                        r.norm_name = normalize_city_key(hu_val)

            r.aliases = merge_aliases(r.aliases, [r.name, r.name_hu])

        all_rows = CityStat.query.all()
        bilingual_rows = [r for r in all_rows if r.name_hu and normalize_city_key(r.name_hu) != r.norm_name]
        for r in list(all_rows):
            if r.name_hu and normalize_city_key(r.name_hu) != r.norm_name:
                continue
            for br in bilingual_rows:
                if br.id == r.id:
                    continue
                br_alt_norm = normalize_city_key(br.name_hu)
                br_aliases = [p for p in (br.aliases or '').split('|') if p]
                if br.norm_name == r.norm_name or br_alt_norm == r.norm_name or r.norm_name in br_aliases:
                    if haversine_km(float(r.lat), float(r.lng), float(br.lat), float(br.lng)) <= 12.0:
                        br.use_count = (br.use_count or 0) + (r.use_count or 0)
                        br.search_count = (br.search_count or 0) + (r.search_count or 0)
                        br.aliases = merge_aliases(br.aliases, [br.name, br.name_hu, r.name])
                        db.session.delete(r)
                        break

        db.session.commit()

        trips = Trip.query.all()
        for t in trips:
            for c_name, c_lat, c_lng in [
                (t.start_city, t.start_latitude, t.start_longitude),
                (t.destination_city, t.destination_latitude, t.destination_longitude)
            ]:
                if not c_name or c_lat is None or c_lng is None:
                    continue
                clean = c_name.strip()
                norm = normalize_city_key(clean)
                if not norm:
                    continue
                stat = find_existing_city_record(norm, "", float(c_lat), float(c_lng))
                if not stat:
                    db.session.add(CityStat(
                        name=clean,
                        norm_name=norm,
                        norm_county="",
                        aliases=merge_aliases(None, [clean]),
                        subtitle="Románia",
                        lat=float(c_lat),
                        lng=float(c_lng),
                        importance=0,
                        use_count=1,
                        search_count=0
                    ))
                else:
                    if (stat.use_count or 0) < 1:
                        stat.use_count = 1
                    stat.aliases = merge_aliases(stat.aliases, [stat.name, stat.name_hu, clean])

        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print("Település statisztika szinkronizálási figyelmeztetés:", e)


with app.app_context():
    db.create_all()
    ensure_schema_updates()
    cleanup_and_sync_city_stats()


def track_city_activity(name, lat=None, lng=None, subtitle="Románia", is_ride_creation=False, name_hu=None, commit=True):
    """Növeli egy település keresési vagy útmeghirdetési népszerűségi számlálóját."""
    if not name or not name.strip():
        return
    clean_name = name.strip()
    norm = normalize_city_key(clean_name)
    if not norm:
        return

    use_inc = 3 if is_ride_creation else 0
    search_inc = 0 if is_ride_creation else 1
    clean_alt = name_hu.strip() if (name_hu and name_hu.strip()) else None
    alt_norm = normalize_city_key(clean_alt) if clean_alt else ""
    clean_sub = clean_county_label(subtitle)
    norm_cnty = normalize_county_key(clean_sub)
    extra_aliases = [clean_name]
    if clean_alt:
        extra_aliases.append(clean_alt)

    try:
        stat = find_existing_city_record(norm, clean_sub, lat, lng, alt_norm_names=[alt_norm] if alt_norm else None)
        if stat:
            stat.use_count = (stat.use_count or 0) + use_inc
            stat.search_count = (stat.search_count or 0) + search_inc
            if clean_alt and alt_norm != stat.norm_name and not stat.name_hu:
                stat.name_hu = clean_alt
            elif norm != stat.norm_name and not stat.name_hu:
                stat.name_hu = clean_name
            stat.aliases = merge_aliases(stat.aliases, extra_aliases + [stat.name, stat.name_hu])
            if clean_sub != "Románia" and (not stat.subtitle or stat.subtitle == "Románia"):
                stat.subtitle = clean_sub
                stat.norm_county = norm_cnty
        elif lat is not None and lng is not None:
            db.session.add(CityStat(
                name=clean_name,
                name_hu=clean_alt if (clean_alt and alt_norm != norm) else None,
                norm_name=norm,
                norm_county=norm_cnty,
                aliases=merge_aliases(None, extra_aliases),
                subtitle=clean_sub,
                lat=float(lat),
                lng=float(lng),
                importance=0,
                use_count=use_inc,
                search_count=search_inc
            ))
        if commit:
            db.session.commit()
    except Exception:
        if commit:
            db.session.rollback()


# [SEGÉD: VALIDÁCIÓ, ÉRTESÍTÉSEK ÉS ÉRTÉKELÉSEK]
def format_full_name(raw_name):
    """Teljes név minden szavának nagy kezdőbetűvel történő formázása."""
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
    """Jelszóerősség ellenőrzése: min. 8 karakter, kis- és nagybetű, szám és speciális karakter."""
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
    """Új rendszerértesítés létrehozása adott felhasználó számára."""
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
    """Kiszámítja a sofőr átlagos értékelését és az értékelések darabszámát."""
    try:
        driver_trips = Trip.query.filter_by(driver_id=driver_id).all()
        driver_trip_ids = [t.trip_id for t in driver_trips]
        if not driver_trip_ids:
            return "Új", 0, "Új (0)"

        bookings_for_driver = Booking.query.filter(Booking.trip_id.in_(driver_trip_ids)).all()
        booking_ids = [b.booking_id for b in bookings_for_driver]
        if not booking_ids:
            return "Új", 0, "Új (0)"

        user_reviews = Review.query.filter(Review.booking_id.in_(booking_ids)).all()
        count = len(user_reviews)
        if count == 0:
            return "Új", 0, "Új (0)"

        avg_val = sum((r.rating or 0) for r in user_reviews) / count
        avg_str = f"{avg_val:.1f}"
        return avg_str, count, f"{avg_str} ({count})"
    except Exception:
        return "Új", 0, "Új (0)"


def check_and_notify_completed_trips(user_id):
    """Értesíti a sofőrt, ha egy meghirdetett útjának becsült érkezési ideje már eltelt."""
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
                    f"A(z) {localize_city_name(t.start_city, t.start_latitude, t.start_longitude)} → {localize_city_name(t.destination_city, t.destination_latitude, t.destination_longitude)} utazásod becsült érkezési ideje lejárt. Jelezd, ha megérkeztetek!",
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
    """Minden Jinja sablon számára elérhetővé teszi az olvasatlan értesítéseket és függő jelentkezéseket."""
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
                    s_city = localize_city_name(pb.trip.start_city, pb.trip.start_latitude, pb.trip.start_longitude)
                    d_city = localize_city_name(pb.trip.destination_city, pb.trip.destination_latitude, pb.trip.destination_longitude)
                    unread_notifs_data.append({
                        "id": f"pending_{pb.booking_id}",
                        "booking_id": pb.booking_id,
                        "trip_id": pb.trip_id,
                        "booking_pending": True,
                        "trip_can_complete": False,
                        "is_review_prompt": False,
                        "link": "/profile#pending-requests",
                        "title": "Jóváhagyásra váró jelentkező",
                        "message": f"{p_name} jelentkezett a(z) {s_city} → {d_city} utadra ({pb.seats_bookd} hely).",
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
        csrf_token=get_csrf_token,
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


# [GEOCODING: TELEPÜLÉSKERESŐ ÉS ÚTVONALTERVEZŐ]
def compute_settlement_importance(population=0, feature_code="", place_type=""):
    """Település jelentőségének pontozása lakosságszám és közigazgatási rang (város, megyeszékhely, falu) alapján."""
    pop = int(population or 0)
    fc = (feature_code or "").upper()
    pt = (place_type or "").lower()

    base = 0
    if fc == "PPLC":
        base = 340
    elif fc == "PPLA":
        base = 270
    elif fc in ("PPLA2", "PPLA3") or pt == "city":
        base = 210
    elif pt == "town":
        base = 155
    elif pt == "village" or fc == "PPL":
        base = 40

    pop_score = 0
    if pop > 0:
        pop_score = min(160, int(math.log10(pop + 1) * 32))
        if pop >= 10000 and base < 190:
            base = 190
        elif pop >= 3000 and base < 110:
            base = 110

    return base + pop_score


def _query_open_meteo_ro(q_str, lang):
    """Romániai települések lekérdezése Open-Meteo Geocoding API-ból (magyar vagy román nyelven)."""
    results = []
    try:
        url = (
            f"https://geocoding-api.open-meteo.com/v1/search?name={urllib.parse.quote(q_str)}"
            f"&count=20&language={lang}&countryCode=RO&format=json"
        )
        req = urllib.request.Request(url, headers={'User-Agent': 'RideWmyCarpool/1.0'})
        with urllib.request.urlopen(req, timeout=1.2) as response:
            data = json.loads(response.read().decode('utf-8'))
            for idx, item in enumerate(data.get('results', [])):
                if (item.get('country_code') or '').upper() != 'RO':
                    continue
                fcode = (item.get('feature_code') or '').upper()
                if fcode and not fcode.startswith('PPL'):
                    continue
                cname = (item.get('name') or '').strip()
                if not cname:
                    continue
                subtitle = clean_county_label(item.get('admin1') or item.get('admin2'))
                pop = int(item.get('population') or 0)
                imp = compute_settlement_importance(population=pop, feature_code=fcode)
                results.append({
                    "geonames_id": item.get('id'),
                    "name_ro": cname if lang == 'ro' else None,
                    "name_hu": cname if lang == 'hu' else None,
                    "display_name": cname,
                    "subtitle": subtitle,
                    "lat": float(item['latitude']),
                    "lng": float(item['longitude']),
                    "importance": imp,
                    "rank_idx": idx,
                    "raw_names": [cname]
                })
    except Exception:
        pass
    return results


def _query_photon_settlements(q_str):
    """Romániai települések lekérdezése Komoot Photon (OpenStreetMap) API-ból."""
    results = []
    try:
        url = (
            f"https://photon.komoot.io/api/?q={urllib.parse.quote(q_str)}"
            f"&bbox=20.2,43.6,29.7,48.3&layer=city&layer=locality&limit=15"
        )
        req = urllib.request.Request(url, headers={'User-Agent': 'RideWmyCarpool/1.0'})
        with urllib.request.urlopen(req, timeout=1.2) as response:
            data = json.loads(response.read().decode('utf-8'))
            for idx, feat in enumerate(data.get('features', [])):
                props = feat.get('properties', {})
                cc = (props.get('countrycode') or '').lower()
                if cc and cc != 'ro':
                    continue
                cname = (props.get('name') or props.get('city') or props.get('town') or props.get('village') or '').strip()
                if not cname:
                    continue
                coords = feat.get('geometry', {}).get('coordinates', [])
                if len(coords) < 2:
                    continue
                subtitle = clean_county_label(props.get('county') or props.get('state'))
                osm_uid = f"{props.get('osm_type', '')}:{props.get('osm_id', '')}" if props.get('osm_id') else None
                osm_val = (props.get('osm_value') or '').lower()
                imp = compute_settlement_importance(place_type=osm_val)
                raw_names = [
                    cname,
                    props.get('city'),
                    props.get('town'),
                    props.get('village'),
                    props.get('alt_name'),
                    props.get('old_name'),
                ]
                results.append({
                    "osm_uid": osm_uid,
                    "name_ro": cname,
                    "name_hu": None,
                    "display_name": cname,
                    "subtitle": subtitle,
                    "lat": float(coords[1]),
                    "lng": float(coords[0]),
                    "importance": imp,
                    "rank_idx": idx,
                    "raw_names": raw_names
                })
    except Exception:
        pass
    return results


def _reverse_photon_ro_name(lat, lng):
    """Koordináta alapján visszakeresi a hivatalos román településnevet."""
    try:
        url = f"https://photon.komoot.io/reverse?lon={float(lng)}&lat={float(lat)}"
        req = urllib.request.Request(url, headers={'User-Agent': 'RideWmyCarpool/1.0'})
        with urllib.request.urlopen(req, timeout=0.9) as response:
            data = json.loads(response.read().decode('utf-8'))
            for feat in data.get('features', []):
                props = feat.get('properties', {})
                if (props.get('countrycode') or '').lower() != 'ro':
                    continue
                ro_name = (
                    props.get('city')
                    or props.get('town')
                    or props.get('village')
                    or props.get('name')
                    or ''
                ).strip()
                county = clean_county_label(props.get('county') or props.get('state'))
                if ro_name:
                    return ro_name, county
    except Exception:
        pass
    return None, None


def fetch_and_cache_geocoded_cities(query_raw, limit=15):
    """Párhuzamosan lekérdezi a külső geokódolókat, párosítja a magyar-román neveket és elmenti a DB-be."""
    q_clean = query_raw.strip()
    q_norm = normalize_city_key(q_clean)
    q_comp = compact_city_key(q_clean)
    if len(q_comp) < 2:
        return []

    futures = [
        GEOCODE_EXECUTOR.submit(_query_open_meteo_ro, q_clean, 'hu'),
        GEOCODE_EXECUTOR.submit(_query_open_meteo_ro, q_clean, 'ro'),
        GEOCODE_EXECUTOR.submit(_query_photon_settlements, q_clean),
    ]
    if ' ' in q_norm or '-' in q_norm:
        futures.append(GEOCODE_EXECUTOR.submit(_query_open_meteo_ro, q_comp, 'hu'))

    raw_candidates = []
    try:
        for fut in as_completed(futures, timeout=0.9):
            try:
                raw_candidates.extend(fut.result())
            except Exception:
                pass
    except Exception:
        for fut in futures:
            if fut.done():
                try:
                    raw_candidates.extend(fut.result())
                except Exception:
                    pass

    merged_places = []
    for cand in raw_candidates:
        c_ro = cand.get("name_ro")
        c_hu = cand.get("name_hu")
        c_lat = cand["lat"]
        c_lng = cand["lng"]
        c_ro_norm = normalize_city_key(c_ro)
        c_hu_norm = normalize_city_key(c_hu)

        matched_place = None
        for mp in merged_places:
            if cand.get("geonames_id") and mp.get("geonames_id") == cand["geonames_id"]:
                matched_place = mp
                break
            if cand.get("osm_uid") and mp.get("osm_uid") == cand["osm_uid"]:
                matched_place = mp
                break

            mp_ro_norm = normalize_city_key(mp.get("name_ro"))
            mp_hu_norm = normalize_city_key(mp.get("name_hu"))
            dist = haversine_km(c_lat, c_lng, mp["lat"], mp["lng"])

            if dist <= 6.0:
                if (mp_ro_norm and c_ro_norm and mp_ro_norm == c_ro_norm) or \
                   (mp_hu_norm and c_hu_norm and mp_hu_norm == c_hu_norm) or \
                   (mp_ro_norm and c_hu_norm and mp_ro_norm == c_hu_norm) or \
                   (mp_hu_norm and c_ro_norm and mp_hu_norm == c_ro_norm) or \
                   (not mp.get("name_ro") and c_ro) or \
                   (not mp.get("name_hu") and c_hu):
                    matched_place = mp
                    break

        if matched_place:
            if not matched_place.get("geonames_id") and cand.get("geonames_id"):
                matched_place["geonames_id"] = cand["geonames_id"]
            if not matched_place.get("osm_uid") and cand.get("osm_uid"):
                matched_place["osm_uid"] = cand["osm_uid"]
            if not matched_place.get("name_ro") and c_ro:
                matched_place["name_ro"] = c_ro
            if not matched_place.get("name_hu") and c_hu:
                matched_place["name_hu"] = c_hu
                matched_place["lat"] = c_lat
                matched_place["lng"] = c_lng
            if matched_place["subtitle"] == "Románia" and cand["subtitle"] != "Románia":
                matched_place["subtitle"] = cand["subtitle"]
            matched_place["importance"] = max(matched_place["importance"], cand.get("importance", 0))
            matched_place["rank_idx"] = min(matched_place["rank_idx"], cand.get("rank_idx", 10))
            matched_place["raw_names"].extend(cand.get("raw_names", []))
        else:
            merged_places.append({
                "geonames_id": cand.get("geonames_id"),
                "osm_uid": cand.get("osm_uid"),
                "name_ro": c_ro,
                "name_hu": c_hu,
                "fallback_name": cand.get("display_name"),
                "subtitle": cand["subtitle"],
                "lat": c_lat,
                "lng": c_lng,
                "importance": cand.get("importance", 0),
                "rank_idx": cand.get("rank_idx", 10),
                "raw_names": list(cand.get("raw_names", []))
            })

    merged_places.sort(key=lambda x: (-x["importance"], x["rank_idx"]))
    rev_tasks = {}
    for mp in merged_places[:8]:
        if not mp.get("name_ro") and mp.get("name_hu"):
            hu_norm_lookup = normalize_city_key(mp["name_hu"])
            db_hit = CityStat.query.filter(CityStat.aliases.like(f"%|{hu_norm_lookup}|%")).all()
            found_in_db = False
            for row in db_hit:
                if haversine_km(mp["lat"], mp["lng"], float(row.lat), float(row.lng)) <= 8.0:
                    if row.name_hu:
                        mp["name_ro"] = row.name_hu
                    if mp["subtitle"] == "Románia" and row.subtitle != "Románia":
                        mp["subtitle"] = row.subtitle
                    found_in_db = True
                    break
            if not found_in_db:
                rev_tasks[GEOCODE_EXECUTOR.submit(_reverse_photon_ro_name, mp["lat"], mp["lng"])] = mp

    if rev_tasks:
        try:
            for fut in as_completed(list(rev_tasks.keys()), timeout=0.7):
                mp = rev_tasks[fut]
                try:
                    ro_name, ro_county = fut.result()
                    if ro_name:
                        mp["name_ro"] = ro_name
                        mp["raw_names"].append(ro_name)
                    if ro_county and ro_county != "Románia" and mp["subtitle"] == "Románia":
                        mp["subtitle"] = ro_county
                except Exception:
                    pass
        except Exception:
            pass

    discovered = []
    seen_place_keys = set()

    try:
        for mp in merged_places:
            primary_name = (mp.get("name_hu") or mp.get("name_ro") or mp.get("fallback_name") or "").strip()
            if not primary_name:
                continue
            cand_norm = normalize_city_key(primary_name)
            if not cand_norm:
                continue

            sub_clean = clean_county_label(mp["subtitle"])
            place_key = (cand_norm, normalize_county_key(sub_clean), round(mp["lat"], 1), round(mp["lng"], 1))
            if place_key in seen_place_keys:
                continue
            seen_place_keys.add(place_key)

            secondary_ro = (mp.get("name_ro") or "").strip() or None
            if secondary_ro and normalize_city_key(secondary_ro) == cand_norm:
                secondary_ro = None

            all_alias_tokens = {cand_norm, compact_city_key(cand_norm)}
            if secondary_ro:
                all_alias_tokens.add(normalize_city_key(secondary_ro))
                all_alias_tokens.add(compact_city_key(secondary_ro))
            for rn in mp["raw_names"]:
                if not rn:
                    continue
                for piece in re.split(r'[;,/()]', str(rn)):
                    p = normalize_city_key(piece)
                    if p and len(p) >= 2:
                        all_alias_tokens.add(p)
                        all_alias_tokens.add(compact_city_key(p))

            imp_score = int(mp.get("importance") or 0)
            score = imp_score + max(0, 60 - mp["rank_idx"] * 6)

            sec_norm = normalize_city_key(secondary_ro)
            sec_comp = compact_city_key(secondary_ro)
            cand_comp = compact_city_key(cand_norm)

            if cand_norm == q_norm or (sec_norm and sec_norm == q_norm) or cand_comp == q_comp or (sec_comp and sec_comp == q_comp):
                score += 1000
            elif q_norm in all_alias_tokens or q_compact_match(q_comp, all_alias_tokens):
                score += 960
            elif cand_norm.startswith(q_norm) or (sec_norm and sec_norm.startswith(q_norm)) or cand_comp.startswith(q_comp) or (sec_comp and sec_comp.startswith(q_comp)):
                score += 840
            elif any(a.startswith(q_norm) or a.startswith(q_comp) for a in all_alias_tokens):
                score += 800
            elif q_norm in cand_norm or q_comp in cand_comp or any(q_norm in a or q_comp in a for a in all_alias_tokens):
                score += 480
            else:
                score += 360

            existing = find_existing_city_record(
                cand_norm, sub_clean, mp["lat"], mp["lng"],
                alt_norm_names=[sec_norm] if sec_norm else None
            )
            if not existing:
                db.session.add(CityStat(
                    name=primary_name,
                    name_hu=secondary_ro,
                    norm_name=cand_norm,
                    norm_county=normalize_county_key(sub_clean),
                    aliases=merge_aliases(None, list(all_alias_tokens)),
                    subtitle=sub_clean,
                    lat=mp["lat"],
                    lng=mp["lng"],
                    importance=imp_score,
                    use_count=0,
                    search_count=0
                ))
                pop_score = 0
                db_imp = imp_score
            else:
                if mp.get("name_hu") and normalize_city_key(existing.name) != cand_norm:
                    old_ro = existing.name
                    existing.name = primary_name
                    existing.norm_name = cand_norm
                    existing.name_hu = secondary_ro or old_ro
                elif secondary_ro and not existing.name_hu and normalize_city_key(secondary_ro) != existing.norm_name:
                    existing.name_hu = secondary_ro
                existing.aliases = merge_aliases(existing.aliases, list(all_alias_tokens))
                if imp_score > (existing.importance or 0):
                    existing.importance = imp_score
                if sub_clean != 'Románia' and (not existing.subtitle or existing.subtitle == 'Románia' or not existing.subtitle.endswith('megye')):
                    existing.subtitle = sub_clean
                    existing.norm_county = normalize_county_key(sub_clean)
                pop_score = (existing.use_count or 0) * 2 + (existing.search_count or 0)
                db_imp = existing.importance or 0

            final_secondary = (existing.name_hu if existing else secondary_ro) or None
            discovered.append({
                "id": existing.id if existing else None,
                "name": existing.name if existing else primary_name,
                "name_hu": final_secondary,
                "subtitle": existing.subtitle if existing else sub_clean,
                "lat": float(existing.lat if existing else mp["lat"]),
                "lng": float(existing.lng if existing else mp["lng"]),
                "importance": db_imp,
                "popularity": pop_score,
                "isPopular": (existing.use_count or 0) > 0 if existing else False,
                "score": score + max(0, db_imp - imp_score) + min(pop_score, 20)
            })

        db.session.commit()
    except Exception:
        db.session.rollback()

    discovered.sort(key=lambda x: (-x["score"], x["name"]))
    return discovered[:limit]


def q_compact_match(q_comp, tokens):
    return bool(q_comp) and q_comp in tokens


def resolve_romanian_city(city_name):
    """Településnév feloldása (név, szélesség, hosszúság) hármasra helyi DB-ből vagy külső API-ból."""
    norm = normalize_city_key(city_name)
    comp = compact_city_key(city_name)
    if not comp:
        return None

    exact = (
        CityStat.query
        .filter_by(norm_name=norm)
        .order_by((CityStat.importance + CityStat.use_count * 2 + CityStat.search_count).desc())
        .first()
    )
    if exact:
        return (exact.name, float(exact.lat), float(exact.lng))

    alias_exact = (
        CityStat.query
        .filter(or_(
            CityStat.aliases.like(f"%|{norm}|%"),
            CityStat.aliases.like(f"%|{comp}|%")
        ))
        .order_by((CityStat.importance + CityStat.use_count * 2 + CityStat.search_count).desc())
        .first()
    )
    if alias_exact:
        return (alias_exact.name, float(alias_exact.lat), float(alias_exact.lng))

    discovered = fetch_and_cache_geocoded_cities(city_name, limit=10)
    if discovered:
        best = discovered[0]
        return (best["name"], float(best["lat"]), float(best["lng"]))

    return None


def localize_city_name(raw_city, lat=None, lng=None):
    """Visszaadja a település egységesített magyar/elsődleges nevét a megjelenítéshez."""
    if not raw_city:
        return ""
    clean = raw_city.strip()
    norm = normalize_city_key(clean)
    if not norm:
        return clean
    try:
        stat = find_existing_city_record(norm, "", lat, lng)
        if stat and stat.name:
            return stat.name
    except Exception:
        pass
    return clean


def get_city_search_variants(raw_query):
    """Egy keresett város összes magyar és román névváltozatát visszaadja SQL LIKE szűréshez."""
    clean_q = (raw_query or '').strip()
    norm = normalize_city_key(clean_q)
    comp = compact_city_key(clean_q)
    variants = {clean_q} if clean_q else set()
    if norm and norm != clean_q.lower():
        variants.add(norm)

    if not comp:
        return list(variants)

    matched_rows = CityStat.query.filter(or_(
        CityStat.norm_name == norm,
        CityStat.aliases.like(f"%|{norm}|%"),
        CityStat.aliases.like(f"%|{comp}|%")
    )).all()

    if not matched_rows:
        resolved = resolve_romanian_city(clean_q)
        if resolved:
            variants.add(resolved[0])
            r_norm = normalize_city_key(resolved[0])
            if r_norm:
                variants.add(r_norm)
            matched_rows = CityStat.query.filter(or_(
                CityStat.norm_name == r_norm,
                CityStat.aliases.like(f"%|{r_norm}|%")
            )).all()

    for r in matched_rows:
        if r.name:
            variants.add(r.name)
            n = normalize_city_key(r.name)
            if n:
                variants.add(n)
        if r.name_hu:
            variants.add(r.name_hu)
            nh = normalize_city_key(r.name_hu)
            if nh:
                variants.add(nh)
        if r.aliases:
            for part in r.aliases.split('|'):
                p = part.strip()
                if len(p) >= 3:
                    variants.add(p)

    return [v for v in variants if v]


# --- DINAMIKUS TELEPÜLÉS API ---
@app.route('/api/cities', methods=['GET'])
def api_cities():
    """AJAX végpont a városkereső autocomplete mezőkhöz."""
    q_raw = request.args.get('q', '').strip()
    q_norm = normalize_city_key(q_raw)
    q_comp = compact_city_key(q_raw)
    try:
        limit = min(max(1, int(request.args.get('limit', 15))), 600)
    except ValueError:
        limit = 15

    if not q_comp:
        rows = (
            CityStat.query
            .order_by((CityStat.use_count * 3 + CityStat.search_count + CityStat.importance).desc(), CityStat.name.asc())
            .limit(limit * 2)
            .all()
        )
    else:
        rows = (
            CityStat.query
            .filter(or_(
                CityStat.norm_name.like(f"%{q_norm}%"),
                CityStat.aliases.like(f"%{q_norm}%"),
                CityStat.aliases.like(f"%{q_comp}%")
            ))
            .order_by((CityStat.importance + CityStat.use_count * 2 + CityStat.search_count).desc(), CityStat.name.asc())
            .limit(limit * 4)
            .all()
        )

    results = []
    seen_keys = set()

    def is_duplicate_entry(cand_item):
        c_norm = normalize_city_key(cand_item["name"])
        c_alt = normalize_city_key(cand_item.get("name_hu"))
        c_sub = normalize_county_key(cand_item.get("subtitle"))
        c_lat = float(cand_item["lat"])
        c_lng = float(cand_item["lng"])

        for existing in results:
            e_norm = normalize_city_key(existing["name"])
            e_alt = normalize_city_key(existing.get("name_hu"))
            e_sub = normalize_county_key(existing.get("subtitle"))
            dist = haversine_km(c_lat, c_lng, float(existing["lat"]), float(existing["lng"]))

            if dist <= 12.0:
                if c_norm == e_norm and (c_sub == e_sub or not c_sub or not e_sub):
                    return True
                if (c_alt and c_alt == e_norm) or (e_alt and e_alt == c_norm) or (c_alt and e_alt and c_alt == e_alt):
                    return True
        return False

    for r in rows:
        sub_clean = clean_county_label(r.subtitle)
        pkey = (r.norm_name, normalize_county_key(sub_clean), round(float(r.lat), 1), round(float(r.lng), 1))
        if pkey in seen_keys:
            continue

        pop_score = (r.use_count or 0) * 2 + (r.search_count or 0)
        imp_score = int(r.importance or 0)
        alias_tokens = [p for p in (r.aliases or '').split('|') if p]
        alt_norm = normalize_city_key(r.name_hu)
        alt_comp = compact_city_key(r.name_hu)
        r_comp = compact_city_key(r.norm_name)

        if not q_comp:
            rank_score = 100 + imp_score + min(pop_score, 30)
        elif r.norm_name == q_norm or (alt_norm and alt_norm == q_norm) or r_comp == q_comp or (alt_comp and alt_comp == q_comp):
            rank_score = 1000 + imp_score + min(pop_score, 20)
        elif q_norm in alias_tokens or q_comp in alias_tokens:
            rank_score = 960 + imp_score + min(pop_score, 20)
        elif r.norm_name.startswith(q_norm) or (alt_norm and alt_norm.startswith(q_norm)) or r_comp.startswith(q_comp) or (alt_comp and alt_comp.startswith(q_comp)):
            rank_score = 840 + imp_score + min(pop_score, 20)
        elif any(a.startswith(q_norm) or a.startswith(q_comp) for a in alias_tokens):
            rank_score = 800 + imp_score + min(pop_score, 20)
        elif any(w.startswith(q_norm) for w in re.split(r'[\s-]+', r.norm_name)) or (alt_norm and any(w.startswith(q_norm) for w in re.split(r'[\s-]+', alt_norm))):
            rank_score = 650 + imp_score + min(pop_score, 20)
        else:
            rank_score = 480 + imp_score + min(pop_score, 20)

        candidate_obj = {
            "id": r.id,
            "name": r.name,
            "name_hu": r.name_hu,
            "aliases": r.aliases or "",
            "subtitle": sub_clean,
            "lat": float(r.lat),
            "lng": float(r.lng),
            "importance": imp_score,
            "popularity": pop_score,
            "isPopular": (r.use_count or 0) > 0,
            "_rank": rank_score
        }

        if is_duplicate_entry(candidate_obj):
            continue

        seen_keys.add(pkey)
        results.append(candidate_obj)

    has_strong_bilingual_hit = any(item["_rank"] >= 800 and item["importance"] > 0 for item in results)
    if len(q_comp) >= 2 and (not has_strong_bilingual_hit or len(results) < 6):
        extra = fetch_and_cache_geocoded_cities(q_raw, limit=15)
        for item in extra:
            inorm = normalize_city_key(item["name"])
            sub_clean = clean_county_label(item["subtitle"])
            pkey = (inorm, normalize_county_key(sub_clean), round(float(item["lat"]), 1), round(float(item["lng"]), 1))
            if pkey in seen_keys:
                continue
            candidate_obj = {
                "id": item.get("id"),
                "name": item["name"],
                "name_hu": item.get("name_hu"),
                "aliases": "",
                "subtitle": sub_clean,
                "lat": item["lat"],
                "lng": item["lng"],
                "importance": item.get("importance", 0),
                "popularity": item["popularity"],
                "isPopular": item["isPopular"],
                "_rank": item["score"]
            }
            if is_duplicate_entry(candidate_obj):
                continue
            seen_keys.add(pkey)
            results.append(candidate_obj)

    if q_comp:
        results.sort(key=lambda x: (-x["_rank"], x["name"]))

    for item in results:
        item.pop("_rank", None)

    return jsonify(results[:limit])


@app.route('/api/cities/track', methods=['POST'])
def api_track_city():
    """Település kiválasztásának naplózása népszerűségi statisztikához."""
    data = request.get_json(silent=True) or {}
    track_city_activity(
        name=data.get('name', ''),
        lat=data.get('lat'),
        lng=data.get('lng'),
        subtitle=data.get('subtitle', 'Románia'),
        is_ride_creation=bool(data.get('is_ride_creation', False)),
        name_hu=data.get('name_hu', ''),
        commit=True
    )
    return jsonify({"status": "ok"})


ROUTE_CACHE = {}


def calculate_route_info(f_lat, f_lng, t_lat, t_lng):
    """Közúti menetidő (perc) és távolság (km) lekérése OSRM API-ból, hiba esetén légvonalbeli becsléssel."""
    key = (round(float(f_lat), 4), round(float(f_lng), 4), round(float(t_lat), 4), round(float(t_lng), 4))
    if key in ROUTE_CACHE:
        return ROUTE_CACHE[key]
    try:
        url = f"https://router.project-osrm.org/route/v1/driving/{key[1]},{key[0]};{key[3]},{key[2]}?overview=false"
        req = urllib.request.Request(url, headers={'User-Agent': 'RideWmyCarpool/1.0'})
        with urllib.request.urlopen(req, timeout=1.5) as resp:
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


def prewarm_route_cache(trips):
    """Több utazás útvonaladatainak párhuzamos előtöltése a gyorsabb oldalbetöltésért."""
    uncached_coords = set()
    for trip in trips:
        f_lat = float(trip.start_latitude) if trip.start_latitude else 46.5425
        f_lng = float(trip.start_longitude) if trip.start_longitude else 24.5575
        t_lat = float(trip.destination_latitude) if trip.destination_latitude else 46.7712
        t_lng = float(trip.destination_longitude) if trip.destination_longitude else 23.6236
        key = (round(f_lat, 4), round(f_lng, 4), round(t_lat, 4), round(t_lng, 4))
        if key not in ROUTE_CACHE:
            uncached_coords.add(key)

    if not uncached_coords:
        return

    futures = [
        GEOCODE_EXECUTOR.submit(calculate_route_info, k[0], k[1], k[2], k[3])
        for k in list(uncached_coords)[:15]
    ]
    try:
        for fut in as_completed(futures, timeout=1.5):
            try:
                fut.result()
            except Exception:
                pass
    except Exception:
        pass


def get_trip_timing(trip):
    """Visszaadja egy utazás indulási/érkezési óráját, formázott menetidejét és távolságát."""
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


def get_rides_data_list(trips):
    """Trip objektumok listáját alakítja át frontend-kompatibilis szótárlistává."""
    prewarm_route_cache(trips)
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
            "from": localize_city_name(trip.start_city, trip.start_latitude, trip.start_longitude) if trip.start_city else "Kiindulás",
            "to": localize_city_name(trip.destination_city, trip.destination_latitude, trip.destination_longitude) if trip.destination_city else "Úticél",
            "fromLat": float(trip.start_latitude) if trip.start_latitude else 46.5425,
            "fromLng": float(trip.start_longitude) if trip.start_longitude else 24.5575,
            "toLat": float(trip.destination_latitude) if trip.destination_latitude else 46.7712,
            "toLng": float(trip.destination_longitude) if trip.destination_longitude else 23.6236,
            "price": f"{format_price_ron(trip.price_per_seat)} RON",
            "seats": f"{trip.available_seats} szabad hely",
            "startTime": trip.departure_time.strftime('%Y. %m. %d.') if trip.departure_time else "2026. 10. 25.",
            "startHour": start_hour,
            "endTime": end_hour,
            "duration": duration_str,
            "distance": distance_str,
            "car": f"{trip.car.brand} {trip.car.model}" if trip.car else "Volkswagen Golf"
        })
    return rides_data


# [ÚTVONAL: ÉRTESÍTÉSEK, FŐOLDAL ÉS KERESÉS]
@app.route('/notifications/read', methods=['POST'])
def mark_all_notifications_read():
    """Összes olvasatlan értesítés megjelölése olvasottként."""
    user_id = session.get('user_id')
    if user_id:
        Notification.query.filter_by(user_id=user_id, is_read=False).update({"is_read": True})
        db.session.commit()
        session.pop('seen_notif_sig', None)
    return jsonify({"status": "ok"})


@app.route('/notifications/read/<notif_id>', methods=['GET', 'POST'])
def read_single_notification(notif_id):
    """Egy adott értesítés olvasottnak jelölése és átirányítás a céloldalra."""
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


@app.route('/')
@app.route('/home')
def home():
    """Főoldal megjelenítése 3 véletlenszerűen kiválasztott aktív úttal."""
    now = datetime.now()
    trips_from_db = Trip.query.filter(
        Trip.available_seats > 0,
        or_(Trip.is_completed == False, Trip.is_completed.is_(None)),
        or_(Trip.departure_time.is_(None), Trip.departure_time > now)
    ).all()
    rides_data = get_rides_data_list(trips_from_db)
    random_rides = random.sample(rides_data, min(len(rides_data), 3)) if rides_data else []
    return render_template('home.html', rides=random_rides)


@app.route('/search')
def search():
    """Utak keresése indulási/érkezési város, dátum és kívánt utasszám alapján."""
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
        resolved_from = resolve_romanian_city(from_query)
        if resolved_from:
            track_city_activity(
                resolved_from[0], resolved_from[1], resolved_from[2],
                is_ride_creation=False, commit=False
            )
        from_variants = get_city_search_variants(from_query)
        query = query.filter(or_(*(Trip.start_city.ilike(f"%{v}%") for v in from_variants)))

    if to_query:
        resolved_to = resolve_romanian_city(to_query)
        if resolved_to:
            track_city_activity(
                resolved_to[0], resolved_to[1], resolved_to[2],
                is_ride_creation=False, commit=False
            )
        to_variants = get_city_search_variants(to_query)
        query = query.filter(or_(*(Trip.destination_city.ilike(f"%{v}%") for v in to_variants)))

    if from_query or to_query:
        db.session.commit()

    if date_query:
        query = query.filter(db.func.date(Trip.departure_time) == date_query)
    if seats_query and seats_query.isdigit():
        query = query.filter(Trip.available_seats >= int(seats_query))

    trips_from_db = query.order_by(Trip.departure_time.asc()).all()
    rides_data = get_rides_data_list(trips_from_db)
    return render_template('index.html', rides=rides_data)


# [ÚTVONAL: PROFIL ÉS AUTÓ KEZELÉS]
@app.route('/profile')
def profile():
    """Felhasználói profiloldal: saját adatok, autó, foglalások, meghirdetett utak és értékelések."""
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
                        s_hu = localize_city_name(b_obj.trip.start_city, b_obj.trip.start_latitude, b_obj.trip.start_longitude)
                        d_hu = localize_city_name(b_obj.trip.destination_city, b_obj.trip.destination_latitude, b_obj.trip.destination_longitude)
                        trip_label = f"{s_hu} → {d_hu}"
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
    all_related_trips = [b.trip for b in user_bookings if b.trip] + driver_trips
    prewarm_route_cache(all_related_trips)

    upcoming_bookings = []
    past_bookings = []

    for b in user_bookings:
        if not b.trip:
            continue
        t = b.trip
        start_hour, end_hour, _, distance_str, dist_km = get_trip_timing(t)
        price_per_seat_num = round(float(t.price_per_seat or 0), 2)
        total_price_num = round(price_per_seat_num * (b.seats_bookd or 0), 2)
        dep_ts = int(t.departure_time.timestamp()) if t.departure_time else 9999999999
        can_edit_booking = (not bool(t.is_completed)) and (not t.departure_time or (t.departure_time - now) > timedelta(hours=24))
        max_selectable_seats = (b.seats_bookd or 0) + (t.available_seats or 0)
        already_reviewed = bool(Review.query.filter_by(booking_id=b.booking_id, reviewer_id=current_user_id).first())

        item = {
            "booking_id": b.booking_id,
            "trip_id": t.trip_id,
            "is_confirmed": bool(b.booking_status),
            "is_completed": bool(t.is_completed),
            "already_reviewed": already_reviewed,
            "date_str": format_date_hu(t.departure_time),
            "start_hour": start_hour,
            "end_hour": end_hour,
            "from_city": localize_city_name(t.start_city, t.start_latitude, t.start_longitude) if t.start_city else "Kiindulás",
            "to_city": localize_city_name(t.destination_city, t.destination_latitude, t.destination_longitude) if t.destination_city else "Úticél",
            "seats_booked": b.seats_bookd,
            "booked_seats": b.seats_bookd,
            "max_selectable_seats": max_selectable_seats,
            "can_edit_booking": can_edit_booking,
            "price_per_seat": format_price_ron(price_per_seat_num),
            "total_price": format_price_ron(total_price_num),
            "price_val": total_price_num,
            "distance_str": distance_str,
            "distance_km": dist_km,
            "dep_timestamp": dep_ts
        }
        if t.is_completed or (t.departure_time and t.departure_time < now):
            past_bookings.append(item)
        else:
            upcoming_bookings.append(item)

    my_trips = []
    completed_my_trips = []
    pending_bookings = []

    for t in driver_trips:
        start_hour, end_hour, _, distance_str, dist_km = get_trip_timing(t)
        s_hu = localize_city_name(t.start_city, t.start_latitude, t.start_longitude) if t.start_city else "Kiindulás"
        d_hu = localize_city_name(t.destination_city, t.destination_latitude, t.destination_longitude) if t.destination_city else "Úticél"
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
                    "from_city": s_hu,
                    "to_city": d_hu,
                    "date_str": format_date_hu(t.departure_time),
                    "start_hour": start_hour,
                    "seats": tb.seats_bookd,
                    "total_price": format_price_ron(float(t.price_per_seat or 0) * tb.seats_bookd)
                })
            else:
                confirmed_count += 1

        dep_ts = int(t.departure_time.timestamp()) if t.departure_time else 9999999999
        has_started = bool(not t.departure_time or now >= t.departure_time)
        price_val = round(float(t.price_per_seat), 2) if t.price_per_seat else 0

        trip_item = {
            "trip_id": t.trip_id,
            "date_str": format_date_hu(t.departure_time),
            "start_hour": start_hour,
            "end_hour": end_hour,
            "from_city": s_hu,
            "to_city": d_hu,
            "available_seats": t.available_seats,
            "booked_seats": total_booked_seats,
            "price_per_seat": format_price_ron(price_val),
            "price_val": price_val,
            "distance_str": distance_str,
            "distance_km": dist_km,
            "dep_timestamp": dep_ts,
            "car_name": f"{t.car.brand} {t.car.model}" if t.car else "Nincs megadva",
            "pending_count": pending_count,
            "confirmed_count": confirmed_count,
            "is_completed": bool(t.is_completed),
            "has_started": has_started
        }

        if t.is_completed:
            completed_my_trips.append(trip_item)
        else:
            my_trips.append(trip_item)

    upcoming_bookings.sort(key=lambda x: (x["dep_timestamp"], x["booking_id"]))
    past_bookings.sort(key=lambda x: (-x["dep_timestamp"], -x["booking_id"]))
    my_trips.sort(key=lambda x: (x["dep_timestamp"], x["trip_id"]))
    completed_my_trips.sort(key=lambda x: (-x["dep_timestamp"], -x["trip_id"]))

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
        completed_my_trips=completed_my_trips,
        pending_bookings=pending_bookings
    )


@app.route('/profile/edit', methods=['POST'])
def edit_profile():
    """Személyes adatok (név, telefonszám) és az elsődleges autó adatainak frissítése."""
    if 'user_id' not in session:
        return redirect(url_for('login'))

    current_user_id = session['user_id']
    user = db.session.get(User, current_user_id)
    if not user:
        session.clear()
        return redirect(url_for('login'))

    new_name = format_full_name(request.form.get('full_name', '').strip())
    new_phone = request.form.get('phone', '').strip()

    if new_phone and not re.fullmatch(r'[0-9]{10}', new_phone):
        flash("A telefonszámnak pontosan 10 számjegyből kell állnia (pl. 0712345678)!", "warning")
        return redirect(url_for('profile'))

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
    """Felhasználói fiók végleges törlése és a jövőbeli foglalások helyeinek felszabadítása."""
    if 'user_id' not in session:
        return redirect(url_for('login'))

    now = datetime.now()
    user = db.session.get(User, session['user_id'])
    if user:
        for b in user.bookings:
            if b.trip and not b.trip.is_completed and (not b.trip.departure_time or b.trip.departure_time > now):
                b.trip.available_seats += (b.seats_bookd or 0)
        db.session.delete(user)
        db.session.commit()

    session.clear()
    flash("A profilod és minden hozzá tartozó adat véglegesen törölve lett.", "info")
    return redirect(url_for('home'))


# [ÚTVONAL: UTAZÁS KEZELÉSE ÉS BEFEJEZÉSE]
@app.route('/manage-ride/<int:trip_id>', methods=['GET', 'POST'])
def manage_ride(trip_id):
    """Sofőr utazáskezelő felülete: időpont, ár, helyek, feltételek módosítása és utasok kezelése."""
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
    active_bookings = [b for b in bookings if db.session.get(User, b.pasinger_id)]
    booked_seats_total = sum((b.seats_bookd or 0) for b in active_bookings)
    total_seats = (trip.available_seats or 0) + booked_seats_total
    car_capacity = trip.car.seats if (trip.car and trip.car.seats) else 4
    max_passenger_seats = max(car_capacity, total_seats)
    max_available_seats = max(0, max_passenger_seats - booked_seats_total)

    # Ha már legalább 1 utas jelentkezett az utazásra, az ár nem módosítható
    can_edit_price = (not bool(trip.is_completed)) and (len(active_bookings) == 0)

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

        if price_str:
            try:
                parsed_price = max(1.0, round(float(price_str), 2))
                if not can_edit_price:
                    if abs(parsed_price - old_price) > 0.005:
                        flash("Már jelentkezett utas erre az utazásra, ezért az ár/fő már nem módosítható!", "warning")
                else:
                    trip.price_per_seat = parsed_price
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
        if abs(float(trip.price_per_seat or 0) - old_price) > 0.005:
            changes.append(
                f"Ár: {format_price_ron(old_price)} RON → {format_price_ron(trip.price_per_seat)} RON"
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

        # Értesítés küldése a jelentkezett utasoknak, ha az út paraméterei megváltoztak
        if changes:
            booked_users = {b.pasinger_id for b in trip.bookings if b.pasinger_id}
            details_text = " • ".join(changes)
            s_hu = localize_city_name(trip.start_city, trip.start_latitude, trip.start_longitude)
            d_hu = localize_city_name(trip.destination_city, trip.destination_latitude, trip.destination_longitude)
            msg = f"A(z) {s_hu} → {d_hu} utazás módosult ({details_text})."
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
    for b in active_bookings:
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
        can_edit_price=can_edit_price,
        can_remove_passenger=can_remove_passenger,
        min_edit_datetime=min_edit_datetime,
        can_complete_trip=can_complete_trip
    )


@app.route('/trip/<int:trip_id>/complete', methods=['POST'])
def complete_trip(trip_id):
    """Utazás befejezettnek jelölése a sofőr által, és értékelési értesítés küldése az utasoknak."""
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
        s_hu = localize_city_name(trip.start_city, trip.start_latitude, trip.start_longitude)
        d_hu = localize_city_name(trip.destination_city, trip.destination_latitude, trip.destination_longitude)

        confirmed_bookings = Booking.query.filter_by(trip_id=trip.trip_id, booking_status=True).all()
        notified_passengers = set()
        for b in confirmed_bookings:
            if b.pasinger_id and b.pasinger_id not in notified_passengers:
                notified_passengers.add(b.pasinger_id)
                create_notification(
                    b.pasinger_id,
                    "Utazás befejezve – Értékeld a sofőrt!",
                    f"A(z) {s_hu} → {d_hu} utazás véget ért. Ha szeretnéd, értékeld {driver_name} sofőrt!",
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
        return redirect(url_for('profile', tab='completed'))
    return redirect(url_for('manage_ride', trip_id=trip_id))


# [ÚTVONAL: FOGLALÁSOK KEZELÉSE]
@app.route('/booking/<int:booking_id>/accept', methods=['POST'])
def accept_booking(booking_id):
    """Utas foglalási kérelmének jóváhagyása a sofőr által."""
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if 'user_id' not in session:
        if is_ajax:
            return jsonify({"status": "unauthorized"}), 401
        return redirect(url_for('login'))

    booking = db.session.get(Booking, booking_id)
    if booking and booking.trip and booking.trip.driver_id == session['user_id']:
        booking.booking_status = True
        Notification.query.filter_by(user_id=session['user_id'], booking_id=booking_id, is_read=False).update({"is_read": True})
        s_hu = localize_city_name(booking.trip.start_city, booking.trip.start_latitude, booking.trip.start_longitude)
        d_hu = localize_city_name(booking.trip.destination_city, booking.trip.destination_latitude, booking.trip.destination_longitude)
        create_notification(
            booking.pasinger_id,
            "Foglalás elfogadva!",
            f"A sofőr elfogadta a jelentkezésedet a(z) {s_hu} → {d_hu} utazásra ({booking.seats_bookd} hely).",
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
    """Utas foglalási kérelmének elutasítása és a lefoglalt helyek felszabadítása."""
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if 'user_id' not in session:
        if is_ajax:
            return jsonify({"status": "unauthorized"}), 401
        return redirect(url_for('login'))

    booking = db.session.get(Booking, booking_id)
    if booking and booking.trip and booking.trip.driver_id == session['user_id']:
        trip_id = booking.trip_id
        from_city = localize_city_name(booking.trip.start_city, booking.trip.start_latitude, booking.trip.start_longitude)
        to_city = localize_city_name(booking.trip.destination_city, booking.trip.destination_latitude, booking.trip.destination_longitude)
        passenger_id = booking.pasinger_id

        booking.trip.available_seats += (booking.seats_bookd or 0)
        Notification.query.filter_by(booking_id=booking_id).update({"is_read": True, "booking_id": None})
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


@app.route('/booking/<int:booking_id>/remove', methods=['POST'])
def remove_passenger(booking_id):
    """Már elfogadott utas eltávolítása az utazásról (csak indulás előtt >24 órával lehetséges)."""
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

        from_city = localize_city_name(trip.start_city, trip.start_latitude, trip.start_longitude)
        to_city = localize_city_name(trip.destination_city, trip.destination_latitude, trip.destination_longitude)
        passenger_id = booking.pasinger_id

        trip.available_seats += (booking.seats_bookd or 0)
        Notification.query.filter_by(booking_id=booking_id).update({"is_read": True, "booking_id": None})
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


@app.route('/update-booking/<int:booking_id>', methods=['POST'])
def update_booking(booking_id):
    """Utas által lefoglalt helyek számának növelése vagy csökkentése (24 órás szabállyal)."""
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
    s_hu = localize_city_name(trip.start_city, trip.start_latitude, trip.start_longitude)
    d_hu = localize_city_name(trip.destination_city, trip.destination_latitude, trip.destination_longitude)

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
        notif_msg = f"{passenger_name} módosította a foglalását ({old_seats} hely → {new_seats} hely) a(z) {s_hu} → {d_hu} utadra."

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
            flash(f"A foglalásod módosítva ({old_seats} → {new_seats} hely). A plusz hely(ek) miatt a sofőr ismételt jóváhagyása után válik megerősítetté.", "success")
        else:
            flash(f"A foglalásod sikeresen módosítva ({old_seats} → {new_seats} hely)!", "success")
    else:
        existing_notif = Notification.query.filter_by(
            user_id=trip.driver_id,
            booking_id=booking.booking_id,
            is_read=False
        ).first()

        notif_msg = f"{passenger_name} csökkentette a lefoglalt helyek számát ({old_seats} hely → {new_seats} hely) a(z) {s_hu} → {d_hu} utadon."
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
    """Foglalás lemondása az utas által (indulás előtt >24 órával lehetséges)."""
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if 'user_id' not in session:
        if is_ajax:
            return jsonify({"status": "unauthorized"}), 401
        return redirect(url_for('login'))

    booking = db.session.get(Booking, booking_id)
    if not booking or booking.pasinger_id != session['user_id']:
        if is_ajax:
            return jsonify({"status": "not_found", "message": "A foglalás nem található."}), 404
        flash("A foglalás nem található.", "danger")
        return redirect(url_for('profile'))

    trip = booking.trip
    now = datetime.now()

    if trip:
        if trip.is_completed or (trip.departure_time and trip.departure_time <= now):
            msg = "A már elindult vagy teljesített utazás foglalása nem mondható le!"
            if is_ajax:
                return jsonify({"status": "blocked", "message": msg}), 400
            flash(msg, "warning")
            return redirect(url_for('profile'))

        if trip.departure_time and (trip.departure_time - now) <= timedelta(hours=24):
            msg = "Indulás előtt 24 órával a foglalás már nem mondható le!"
            if is_ajax:
                return jsonify({"status": "blocked", "message": msg}), 400
            flash(msg, "warning")
            return redirect(url_for('profile'))

        trip.available_seats += (booking.seats_bookd or 0)
        s_hu = localize_city_name(trip.start_city, trip.start_latitude, trip.start_longitude)
        d_hu = localize_city_name(trip.destination_city, trip.destination_latitude, trip.destination_longitude)
        Notification.query.filter_by(booking_id=booking_id).update({"is_read": True, "booking_id": None})
        create_notification(
            trip.driver_id,
            "Foglalás lemondva",
            f"{session.get('user_name', 'Egy utas')} lemondta a foglalását a(z) {s_hu} → {d_hu} utadról.",
            link=f"/manage-ride/{booking.trip_id}",
            icon="bi-calendar-x-fill"
        )
    else:
        Notification.query.filter_by(booking_id=booking_id).update({"is_read": True, "booking_id": None})

    db.session.delete(booking)
    db.session.commit()
    session.pop('seen_notif_sig', None)

    if is_ajax:
        return jsonify({"status": "ok", "message": "A foglalás sikeresen lemondva."})

    flash("A foglalás sikeresen lemondva.", "info")
    return redirect(url_for('profile'))


@app.route('/delete-trip/<int:trip_id>', methods=['POST'])
def delete_trip(trip_id):
    """Meghirdetett utazás törlése a sofőr által, értesítve az összes érintett utast."""
    if 'user_id' not in session:
        return redirect(url_for('login'))

    trip = db.session.get(Trip, trip_id)
    if trip and trip.driver_id == session['user_id']:
        booked_users = {b.pasinger_id for b in trip.bookings if b.pasinger_id}
        s_hu = localize_city_name(trip.start_city, trip.start_latitude, trip.start_longitude)
        d_hu = localize_city_name(trip.destination_city, trip.destination_latitude, trip.destination_longitude)
        for uid in booked_users:
            create_notification(
                uid,
                "Utazás törölve",
                f"A sofőr törölte a(z) {s_hu} → {d_hu} meghirdetett utazást.",
                link="/search",
                icon="bi-exclamation-triangle-fill"
            )
        Notification.query.filter_by(trip_id=trip.trip_id).update({"is_read": True, "trip_id": None})
        db.session.delete(trip)
        db.session.commit()
        session.pop('seen_notif_sig', None)
        flash("A meghirdetett utad törölve lett.", "info")

    return redirect(url_for('profile', tab='hosted'))


# [ÚTVONAL: ÉRTÉKELÉSEK ÉS UTAZÁS RÉSZLETEI]
@app.route('/reviews', methods=['GET', 'POST'])
def reviews():
    """Sofőr értékelése egy lezajlott és jóváhagyott utazás után."""
    if 'user_id' not in session:
        flash("Értékelés írásához kérjük, jelentkezz be!", "warning")
        return redirect(url_for('login'))

    current_user_id = session['user_id']
    now = datetime.now()

    if request.method == 'POST':
        try:
            trip_id = int(request.form.get('trip_id', 0))
            rating_val = max(1, min(5, int(request.form.get('rating', 5))))
        except (TypeError, ValueError):
            flash("Érvénytelen értékelési adatok.", "danger")
            return redirect(url_for('reviews'))

        comment = request.form.get('comment', '').strip()
        trip = db.session.get(Trip, trip_id)

        if not trip:
            flash("A kiválasztott utazás nem található.", "danger")
            return redirect(url_for('reviews'))

        if trip.driver_id == current_user_id:
            flash("A saját meghirdetett utadat nem értékelheted!", "warning")
            return redirect(url_for('profile'))

        booking = Booking.query.filter_by(
            trip_id=trip_id,
            pasinger_id=current_user_id,
            booking_status=True
        ).first()

        is_finished = bool(trip.is_completed) or (trip.departure_time and trip.departure_time <= now)
        if not booking or not is_finished:
            flash("Csak olyan lezajlott utazást értékelhetsz, amelyre jóváhagyott foglalásod volt!", "warning")
            return redirect(url_for('profile'))

        existing_review = Review.query.filter_by(
            booking_id=booking.booking_id,
            reviewer_id=current_user_id
        ).first()
        if existing_review:
            flash("Ezt az utazást már korábban értékelted.", "info")
            return redirect(url_for('profile', tab='past'))

        new_review = Review(
            booking_id=booking.booking_id,
            reviewer_id=current_user_id,
            rating=rating_val,
            comment=comment
        )
        db.session.add(new_review)
        db.session.commit()
        flash("Köszönjük az értékelést!", "success")
        return redirect(url_for('profile', tab='past'))

    selected_trip_id = request.args.get('trip_id', type=int)
    user_bookings = Booking.query.filter_by(pasinger_id=current_user_id, booking_status=True).all()
    trips_to_review = []
    seen_trip_ids = set()
    selected_trip = None

    for b in user_bookings:
        if not b.trip or b.trip.driver_id == current_user_id or b.trip.trip_id in seen_trip_ids:
            continue
        is_past_or_done = bool(b.trip.is_completed) or (b.trip.departure_time and b.trip.departure_time <= now)
        if not is_past_or_done:
            continue
        already_reviewed = Review.query.filter_by(booking_id=b.booking_id, reviewer_id=current_user_id).first()
        if already_reviewed:
            continue
        seen_trip_ids.add(b.trip.trip_id)
        driver_name = b.trip.driver.full_name if hasattr(b.trip.driver, 'full_name') else getattr(b.trip.driver, 'name', 'Sofőr')
        s_hu = localize_city_name(b.trip.start_city, b.trip.start_latitude, b.trip.start_longitude)
        d_hu = localize_city_name(b.trip.destination_city, b.trip.destination_latitude, b.trip.destination_longitude)
        item_obj = {
            "trip_id": b.trip.trip_id,
            "label": f"{s_hu} → {d_hu} ({driver_name})"
        }
        trips_to_review.append(item_obj)
        if selected_trip_id and b.trip.trip_id == selected_trip_id:
            selected_trip = item_obj

    if not selected_trip and len(trips_to_review) == 1:
        selected_trip = trips_to_review[0]

    return render_template(
        'reviews.html',
        trips=trips_to_review,
        selected_trip=selected_trip,
        selected_trip_id=selected_trip["trip_id"] if selected_trip else selected_trip_id
    )


@app.route('/ride/<int:trip_id>')
def ride_details(trip_id):
    """Utazás részletes adatlapja térképpel, utazási feltételekkel és foglalási űrlappal."""
    trip = db.session.get(Trip, trip_id)
    if not trip:
        return redirect(url_for('search'))

    now = datetime.now()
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
    existing_seats = 0
    if current_user_id and not is_own_ride:
        user_booking = Booking.query.filter_by(
            trip_id=trip.trip_id,
            pasinger_id=current_user_id
        ).first()
        if user_booking:
            booking_state = "confirmed" if user_booking.booking_status else "pending"
            existing_seats = user_booking.seats_bookd or 0

    is_within_24h = bool(trip.departure_time and (trip.departure_time - now) <= timedelta(hours=24))
    can_modify_booking = (not is_within_24h) and (not bool(trip.is_completed))

    # Elérhetőségek (telefon, e-mail) csak jóváhagyott foglalás esetén láthatók
    can_view_contact = (booking_state == "confirmed") or is_own_ride
    driver_phone = (trip.driver.phone or "Nincs megadva") if (can_view_contact and trip.driver) else None
    driver_email = (trip.driver.email or "Nincs megadva") if (can_view_contact and trip.driver) else None

    luggage_map = {
        'small': ("bi-bag", "Kisméretű csomagok"),
        'medium': ("bi-briefcase", "Közepes csomagok"),
        'large': ("bi-luggage", "Nagyméretű csomagok")
    }
    luggage_icon, luggage_label = luggage_map.get(trip.luggage_size or 'small', ("bi-bag", "Kisméretű csomagok"))

    price_num = round(float(trip.price_per_seat or 0), 2)

    ride_detail = {
        "id": trip.trip_id,
        "driver_id": trip.driver_id,
        "is_own_ride": is_own_ride,
        "is_logged_in": bool(current_user_id),
        "booking_state": booking_state,
        "existing_seats": existing_seats,
        "is_within_24h": is_within_24h,
        "can_modify_booking": can_modify_booking,
        "can_view_contact": can_view_contact,
        "driver_phone": driver_phone,
        "driver_email": driver_email,
        "driver_name": driver_name,
        "rating": driver_rating_badge,
        "date_formatted": formatted_date,
        "from": localize_city_name(trip.start_city, trip.start_latitude, trip.start_longitude) if trip.start_city else "Kiindulás",
        "to": localize_city_name(trip.destination_city, trip.destination_latitude, trip.destination_longitude) if trip.destination_city else "Úticél",
        "from_lat": float(trip.start_latitude) if trip.start_latitude else 46.5425,
        "from_lng": float(trip.start_longitude) if trip.start_longitude else 24.5575,
        "to_lat": float(trip.destination_latitude) if trip.destination_latitude else 46.7712,
        "to_lng": float(trip.destination_longitude) if trip.destination_longitude else 23.6236,
        "start_hour": start_hour,
        "end_hour": end_hour,
        "duration": duration_str,
        "distance": distance_str,
        "car": car_name,
        "price_num": price_num,
        "price_display": format_price_ron(price_num),
        "available_seats": trip.available_seats,
        "is_completed": bool(trip.is_completed),
        "smoking_allowed": bool(trip.smoking_allowed),
        "luggage_icon": luggage_icon,
        "luggage_label": luggage_label,
        "pets_allowed": bool(trip.pets_allowed)
    }

    return render_template('ride_details.html', ride=ride_detail, user=current_user)


@app.route('/book-ride', methods=['POST'])
def book_ride():
    """Hely(ek) lefoglalása az utazásra tranzakciós zárolással (with_for_update)."""
    if 'user_id' not in session:
        flash("Foglaláshoz kérjük, jelentkezz be!", "warning")
        return redirect(url_for('login'))

    try:
        trip_id = int(request.form.get('trip_id', 0))
        seats_requested = max(1, int(request.form.get('seats', 1)))
    except (TypeError, ValueError):
        flash("Érvénytelen foglalási adatok.", "danger")
        return redirect(url_for('search'))

    passenger_id = session['user_id']
    now = datetime.now()

    trip = db.session.query(Trip).filter_by(trip_id=trip_id).with_for_update().first()
    if not trip:
        db.session.rollback()
        return redirect(url_for('search'))

    if trip.driver_id == passenger_id:
        db.session.rollback()
        flash("A saját meghirdetett utadat nem foglalhatod le!", "warning")
        return redirect(url_for('manage_ride', trip_id=trip_id))

    if trip.is_completed or (trip.departure_time and trip.departure_time <= now):
        db.session.rollback()
        flash("Erre az utazásra már nem lehet foglalni.", "warning")
        return redirect(url_for('ride_details', trip_id=trip_id))

    existing_booking = Booking.query.filter_by(
        trip_id=trip.trip_id,
        pasinger_id=passenger_id
    ).first()

    if existing_booking and trip.departure_time and (trip.departure_time - now) <= timedelta(hours=24):
        db.session.rollback()
        flash("Indulás előtt 24 órával a meglévő foglalás már nem módosítható!", "warning")
        return redirect(url_for('ride_details', trip_id=trip_id))

    if (trip.available_seats or 0) >= seats_requested:
        trip.available_seats -= seats_requested

        passenger_name = session.get('user_name', 'Egy utas')
        s_hu = localize_city_name(trip.start_city, trip.start_latitude, trip.start_longitude)
        d_hu = localize_city_name(trip.destination_city, trip.destination_latitude, trip.destination_longitude)

        if existing_booking:
            old_seats = existing_booking.seats_bookd or 0
            new_total_seats = old_seats + seats_requested
            existing_booking.seats_bookd = new_total_seats
            existing_booking.booking_status = False
            existing_booking.creatid_at = now

            existing_notif = Notification.query.filter_by(
                user_id=trip.driver_id,
                booking_id=existing_booking.booking_id,
                is_read=False
            ).first()

            notif_title = "Foglalás módosítva!"
            notif_msg = f"{passenger_name} további {seats_requested} helyet foglalt a(z) {s_hu} → {d_hu} utadra (összesen {new_total_seats} hely)."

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
                f"{passenger_name} jelentkezett a(z) {s_hu} → {d_hu} utadra ({seats_requested} hely).",
                link="/profile#pending-requests",
                icon="bi-person-plus-fill",
                booking_id=booking.booking_id
            )
            db.session.commit()
            flash("Foglalási igény elküldve! A sofőr jóváhagyása után válik megerősítetté.", "success")
    else:
        db.session.rollback()
        flash("Nincs elegendő szabad hely erre az útra.", "danger")

    return redirect(url_for('ride_details', trip_id=trip_id))


# [ÚTVONAL: ÚT MEGHIRDETÉSE]
@app.route('/create-ride', methods=['GET', 'POST'])
def create_ride():
    """Új telekocsi út meghirdetése, opcionális új autó rögzítésével és város-koordináta feloldással."""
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
        raw_from_city = request.form.get('from', '').strip()
        raw_to_city = request.form.get('to', '').strip()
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

        from_lat_raw = request.form.get('from_lat', '').strip()
        from_lng_raw = request.form.get('from_lng', '').strip()
        to_lat_raw = request.form.get('to_lat', '').strip()
        to_lng_raw = request.form.get('to_lng', '').strip()

        if from_lat_raw and from_lng_raw:
            try:
                f_lat, f_lng = float(from_lat_raw), float(from_lng_raw)
                canonical_from = find_existing_city_record(normalize_city_key(raw_from_city), "", f_lat, f_lng)
                from_city = canonical_from.name if canonical_from else raw_from_city
            except ValueError:
                from_lat_raw = ""

        if not from_lat_raw or not from_lng_raw:
            resolved_from = resolve_romanian_city(raw_from_city)
            if not resolved_from:
                flash("Kérjük, válassz egy valós romániai indulási települést a listából!", "danger")
                return render_template('create_ride.html', cars=user_cars)
            from_city, f_lat, f_lng = resolved_from

        if to_lat_raw and to_lng_raw:
            try:
                t_lat, t_lng = float(to_lat_raw), float(to_lng_raw)
                canonical_to = find_existing_city_record(normalize_city_key(raw_to_city), "", t_lat, t_lng)
                to_city = canonical_to.name if canonical_to else raw_to_city
            except ValueError:
                to_lat_raw = ""

        if not to_lat_raw or not to_lng_raw:
            resolved_to = resolve_romanian_city(raw_to_city)
            if not resolved_to:
                flash("Kérjük, válassz egy valós romániai érkezési települést a listából!", "danger")
                return render_template('create_ride.html', cars=user_cars)
            to_city, t_lat, t_lng = resolved_to

        if haversine_km(f_lat, f_lng, t_lat, t_lng) < 1.0:
            flash("Az indulási és az érkezési település nem lehet ugyanaz!", "warning")
            return render_template('create_ride.html', cars=user_cars)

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

        if dep_datetime <= datetime.now():
            flash("Az indulási időpont nem lehet a múltban!", "danger")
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
                if existing_car.owner_id != current_user_id:
                    flash("Ez a rendszám már egy másik felhasználóhoz van rögzítve!", "danger")
                    return render_template('create_ride.html', cars=user_cars)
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
                    fallback_car = Car.query.filter_by(plate_num=plate_num, owner_id=current_user_id).first()
                    if fallback_car:
                        car_id = fallback_car.car_id
                    else:
                        flash("Hiba: Ez a rendszám már foglalt!", "danger")
                        return render_template('create_ride.html', cars=user_cars)
        else:
            try:
                selected_car = Car.query.filter_by(car_id=int(car_option), owner_id=current_user_id).first()
            except (TypeError, ValueError):
                selected_car = None
            car_id = selected_car.car_id if selected_car else user_cars[0].car_id

        try:
            price_val = max(1.0, round(float(price), 2)) if price else 1.0
        except (TypeError, ValueError):
            price_val = 1.0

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
            price_per_seat=price_val,
            available_seats=max(1, int(seats)) if (seats and seats.isdigit()) else 1,
            smoking_allowed=smoking_allowed,
            luggage_size=luggage_size,
            pets_allowed=pets_allowed,
            is_completed=False,
            completion_notified=False
        )
        db.session.add(new_trip)

        track_city_activity(from_city, f_lat, f_lng, is_ride_creation=True, commit=False)
        track_city_activity(to_city, t_lat, t_lng, is_ride_creation=True, commit=False)

        db.session.commit()

        flash("Az utad sikeresen meghirdettük!", "success")
        return redirect(url_for('search'))

    return render_template('create_ride.html', cars=user_cars)


# [ÚTVONAL: HITELESÍTÉS ÉS JELSZÓ-VISSZAÁLLÍTÁS]
@app.route('/login', methods=['GET', 'POST'])
def login():
    """Felhasználói bejelentkezés e-mail címmel és jelszóval."""
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')

        user = User.query.filter(func.lower(User.email) == email).first()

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


@app.route('/forgot-password/question', methods=['POST'])
def forgot_password_question():
    """Elfelejtett jelszó 1. lépés: a fiókhoz tartozó biztonsági kérdés lekérése."""
    data = request.get_json(silent=True) or request.form
    email = (data.get('email') or '').strip().lower()

    if not email:
        return jsonify({"status": "error", "message": "Kérjük, add meg az e-mail címedet!"}), 400

    user = User.query.filter(func.lower(User.email) == email).first()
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
    """Elfelejtett jelszó 2. lépés: biztonsági válasz ellenőrzése és új jelszó beállítása."""
    data = request.get_json(silent=True) or request.form
    email = (data.get('email') or '').strip().lower()
    security_answer = data.get('security_answer') or ''
    new_password = data.get('new_password') or ''
    confirm_password = data.get('confirm_password') or ''

    if not email or not security_answer or not new_password:
        return jsonify({"status": "error", "message": "Minden mező kitöltése kötelező!"}), 400

    user = User.query.filter(func.lower(User.email) == email).first()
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


@app.route('/register', methods=['GET', 'POST'])
def register():
    """Új felhasználói fiók regisztrációja telefonszám- és jelszóerősség-ellenőrzéssel."""
    if request.method == 'POST':
        full_name = format_full_name(request.form.get('full_name', '').strip())
        email = request.form.get('email', '').strip().lower()
        phone = request.form.get('phone', '').strip() or None
        password = request.form.get('password', '')
        security_question = request.form.get('security_question', '').strip()
        security_answer = request.form.get('security_answer', '').strip()

        if not full_name or not email or not password or not security_question or not security_answer:
            flash("Minden kötelező mezőt (beleértve a biztonsági kérdést és választ is) ki kell tölteni!", "danger")
            return render_template('register.html')

        if phone and not re.fullmatch(r'[0-9]{10}', phone):
            flash("A telefonszámnak pontosan 10 számjegyből kell állnia (pl. 0712345678)!", "danger")
            return render_template('register.html')

        is_strong, err_msg = validate_password_strength(password)
        if not is_strong:
            flash(err_msg, "danger")
            return render_template('register.html')

        existing_user = User.query.filter(func.lower(User.email) == email).first()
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


@app.route('/logout')
def logout():
    """Munkamenet törlése és kijelentkeztetés."""
    session.clear()
    flash("Sikeresen kijelentkeztél.", "info")
    return redirect(url_for('login'))


if __name__ == '__main__':
    app.run(debug=True)