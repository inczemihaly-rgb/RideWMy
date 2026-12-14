# =========================================================================
# FÁJL: models.py — SQLALCHEMY ORM ADATMODELLEK (RIDEWMY)
# CTRL+F KERESŐSZAVAK A GYORS NAVIGÁCIÓHOZ:
#   [MODELL: USER (FELHASZNÁLÓK)]         - Felhasználói adatok, jelszó- és biztonsági válasz hashelés
#   [MODELL: CAR (AUTÓK)]                 - Regisztrált gépjárművek és rendszámok
#   [MODELL: TRIP (MEGHIRDETETT UTAK)]     - Útvonalak, GPS koordináták, árak és utazási feltételek
#   [MODELL: BOOKING (FOGLALÁSOK)]         - Utasok helyfoglalásai és jóváhagyási státusza
#   [MODELL: REVIEW (ÉRTÉKELÉSEK)]         - Utazás utáni sofőrértékelések
#   [MODELL: NOTIFICATION (ÉRTESÍTÉSEK)]  - Rendszerértesítések tárolása
# =========================================================================

from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()


# [MODELL: USER (FELHASZNÁLÓK)]
class User(db.Model):
    __tablename__ = 'users'

    user_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    full_name = db.Column(db.String(50))
    email = db.Column(db.String(100), unique=True)
    phone = db.Column(db.String(20), nullable=True)
    password_hash = db.Column(db.String(255))
    security_question = db.Column(db.String(150), nullable=True)
    security_answer_hash = db.Column(db.String(255), nullable=True)

    # Kapcsolatok: felhasználó törlésekor a kapcsolódó rekordok is törlődnek
    cars = db.relationship('Car', backref='owner', cascade='all, delete-orphan')
    trips = db.relationship('Trip', backref='driver', cascade='all, delete-orphan')
    bookings = db.relationship('Booking', backref='passenger', cascade='all, delete-orphan')
    notifications = db.relationship('Notification', backref='user', cascade='all, delete-orphan')

    def __init__(self, full_name, email, password_hash, phone=None, security_question=None, security_answer=None):
        self.full_name = full_name
        self.email = email
        self.phone = phone
        self.set_password(password_hash)
        self.security_question = security_question
        self.set_security_answer(security_answer)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def set_security_answer(self, answer):
        """Kisbetűsítve és szóközöktől tisztítva hasheli a biztonsági választ."""
        if answer and answer.strip():
            normalized = " ".join(answer.strip().lower().split())
            self.security_answer_hash = generate_password_hash(normalized)
        else:
            self.security_answer_hash = None

    def check_security_answer(self, answer):
        if not self.security_answer_hash or not answer:
            return False
        normalized = " ".join(answer.strip().lower().split())
        return check_password_hash(self.security_answer_hash, normalized)


# [MODELL: CAR (AUTÓK)]
class Car(db.Model):
    __tablename__ = 'cars'

    car_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    owner_id = db.Column(db.Integer, db.ForeignKey('users.user_id', ondelete='CASCADE'))
    brand = db.Column(db.String(30))
    model = db.Column(db.String(30))
    color = db.Column(db.String(20))
    plate_num = db.Column(db.String(7), unique=True)
    seats = db.Column(db.Integer)

    trips = db.relationship('Trip', backref='car', cascade='all, delete-orphan')


# [MODELL: TRIP (MEGHIRDETETT UTAK)]
class Trip(db.Model):
    __tablename__ = 'trips'

    trip_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    driver_id = db.Column(db.Integer, db.ForeignKey('users.user_id', ondelete='CASCADE'))
    car_id = db.Column(db.Integer, db.ForeignKey('cars.car_id', ondelete='CASCADE'))
    start_city = db.Column(db.String(100), default='Kiindulás')
    destination_city = db.Column(db.String(100), default='Úticél')
    start_latitude = db.Column(db.Numeric(10, 8))
    start_longitude = db.Column(db.Numeric(11, 8))
    destination_latitude = db.Column(db.Numeric(10, 8))
    destination_longitude = db.Column(db.Numeric(11, 8))
    departure_time = db.Column(db.DateTime)
    price_per_seat = db.Column(db.Numeric(6, 2))
    available_seats = db.Column(db.Integer)
    estimated_arival_time = db.Column(db.DateTime)

    # Utazási feltételek
    smoking_allowed = db.Column(db.Boolean, default=False)
    luggage_size = db.Column(db.String(20), default='small')
    pets_allowed = db.Column(db.Boolean, default=False)

    # Befejezés állapota
    is_completed = db.Column(db.Boolean, default=False)
    completion_notified = db.Column(db.Boolean, default=False)

    bookings = db.relationship('Booking', backref='trip', cascade='all, delete-orphan')


# [MODELL: BOOKING (FOGLALÁSOK)]
class Booking(db.Model):
    __tablename__ = 'bookings'

    booking_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    trip_id = db.Column(db.Integer, db.ForeignKey('trips.trip_id', ondelete='CASCADE'))
    pasinger_id = db.Column(db.Integer, db.ForeignKey('users.user_id', ondelete='CASCADE'))
    seats_bookd = db.Column(db.Integer)
    booking_status = db.Column(db.Boolean, default=False)
    creatid_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())

    def get_status_text(self):
        return "Megerősítve" if self.booking_status else "Jóváhagyásra vár"

    reviews = db.relationship('Review', backref='booking', cascade='all, delete-orphan')


# [MODELL: REVIEW (ÉRTÉKELÉSEK)]
class Review(db.Model):
    __tablename__ = 'reviuws'

    reviuw_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    booking_id = db.Column(db.Integer, db.ForeignKey('bookings.booking_id', ondelete='CASCADE'))
    reviewer_id = db.Column(db.Integer, db.ForeignKey('users.user_id', ondelete='CASCADE'))
    rating = db.Column(db.Integer)
    comment = db.Column(db.Text)
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())


# [MODELL: NOTIFICATION (ÉRTESÍTÉSEK)]
class Notification(db.Model):
    __tablename__ = 'notifications'

    notification_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.user_id', ondelete='CASCADE'))
    booking_id = db.Column(db.Integer, nullable=True)
    trip_id = db.Column(db.Integer, nullable=True)
    title = db.Column(db.String(100))
    message = db.Column(db.String(255))
    link = db.Column(db.String(255), default='/profile')
    icon = db.Column(db.String(50), default='bi-bell-fill')
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())