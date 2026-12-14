-- =========================================================================
-- FÁJL: database.sql — RIDEWMY MYSQL ADATBÁZIS SÉMA ÉS MIGRÁCIÓS PARANCSOK
-- CTRL+F KERESŐSZAVAK A GYORS NAVIGÁCIÓHOZ:
--   [SQL: ADATBÁZIS LÉTREHOZÁSA]         - ridewmy adatbázis létrehozása és kiválasztása
--   [SQL: USERS ÉS CARS TÁBLÁK]         - Felhasználók (users) és járművek (cars) táblái
--   [SQL: TRIPS ÉS BOOKINGS TÁBLÁK]      - Utazások (trips) és foglalások (bookings) táblái
--   [SQL: REVIUWS ÉS NOTIFICATIONS]      - Értékelések (reviuws) és értesítések (notifications)
--   [SQL: SÉMA FRISSÍTÉS (ALTER TABLE)]  - Meglévő adatbázis oszlopainak bővítése adatvesztés nélkül
-- =========================================================================

-- [SQL: ADATBÁZIS LÉTREHOZÁSA]
-- 1. Létrehozzuk a ridewmy adatbázist
CREATE DATABASE IF NOT EXISTS ridewmy;

-- 2. Kiválasztjuk használatra
USE ridewmy;

-- [SQL: USERS ÉS CARS TÁBLÁK]
-- 3. Users tábla (telefonszámmal és fiók-helyreállítási adatokkal)
CREATE TABLE IF NOT EXISTS users (
  user_id INT AUTO_INCREMENT PRIMARY KEY,
  full_name VARCHAR(50),
  email VARCHAR(100) UNIQUE,
  phone VARCHAR(20) DEFAULT NULL,
  password_hash VARCHAR(255),
  security_question VARCHAR(150) DEFAULT NULL,
  security_answer_hash VARCHAR(255) DEFAULT NULL
);

-- 4. Cars tábla (a tulajdonos törlésekor kaszkádolva törlődnek az autói is)
CREATE TABLE IF NOT EXISTS cars (
  car_id INT AUTO_INCREMENT PRIMARY KEY,
  owner_id INT,
  brand VARCHAR(30),
  model VARCHAR(30),
  color VARCHAR(20),
  plate_num VARCHAR(7) UNIQUE,
  seats INT,
  FOREIGN KEY (owner_id) REFERENCES users(user_id) ON DELETE CASCADE
);

-- [SQL: TRIPS ÉS BOOKINGS TÁBLÁK]
-- 5. Trips tábla (koordinátákkal, utazási preferenciákkal és befejezés állapottal)
CREATE TABLE IF NOT EXISTS trips (
  trip_id INT AUTO_INCREMENT PRIMARY KEY,
  driver_id INT,
  car_id INT,
  start_city VARCHAR(100) DEFAULT 'Kiindulás',
  destination_city VARCHAR(100) DEFAULT 'Úticél',
  start_latitude DECIMAL(10, 8),
  start_longitude DECIMAL(11, 8),
  destination_latitude DECIMAL(10, 8),
  destination_longitude DECIMAL(11, 8),
  departure_time DATETIME,
  price_per_seat DECIMAL(10, 2),
  available_seats INT,
  estimated_arival_time DATETIME,
  smoking_allowed TINYINT(1) DEFAULT 0,
  luggage_size VARCHAR(20) DEFAULT 'small',
  pets_allowed TINYINT(1) DEFAULT 0,
  is_completed TINYINT(1) DEFAULT 0,
  completion_notified TINYINT(1) DEFAULT 0,
  FOREIGN KEY (driver_id) REFERENCES users(user_id) ON DELETE CASCADE,
  FOREIGN KEY (car_id) REFERENCES cars(car_id) ON DELETE CASCADE
);

-- 6. Bookings tábla (utasok foglalásai és jóváhagyási státusza)
CREATE TABLE IF NOT EXISTS bookings (
  booking_id INT AUTO_INCREMENT PRIMARY KEY,
  trip_id INT,
  pasinger_id INT,
  seats_bookd INT,
  booking_status BOOLEAN DEFAULT TRUE,
  creatid_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (trip_id) REFERENCES trips(trip_id) ON DELETE CASCADE,
  FOREIGN KEY (pasinger_id) REFERENCES users(user_id) ON DELETE CASCADE
);

-- [SQL: REVIUWS ÉS NOTIFICATIONS]
-- 7. Reviews tábla (1-5 csillagos értékelések szöveges véleménnyel)
CREATE TABLE IF NOT EXISTS reviuws (
  reviuw_id INT AUTO_INCREMENT PRIMARY KEY,
  booking_id INT,
  reviewer_id INT,
  rating INT CHECK (rating >= 1 AND rating <= 5),
  comment TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (booking_id) REFERENCES bookings(booking_id) ON DELETE CASCADE,
  FOREIGN KEY (reviewer_id) REFERENCES users(user_id) ON DELETE CASCADE
);

-- 8. Notifications tábla (alkalmazáson belüli értesítések és gyorsművelet hivatkozások)
CREATE TABLE IF NOT EXISTS notifications (
  notification_id INT AUTO_INCREMENT PRIMARY KEY,
  user_id INT,
  booking_id INT DEFAULT NULL,
  trip_id INT DEFAULT NULL,
  title VARCHAR(100),
  message VARCHAR(255),
  link VARCHAR(255) DEFAULT '/profile',
  icon VARCHAR(50) DEFAULT 'bi-bell-fill',
  is_read TINYINT(1) DEFAULT 0,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

-- [SQL: SÉMA FRISSÍTÉS (ALTER TABLE)]
-- Ha már létezik az adatbázis, ezekkel frissítheted adatvesztés nélkül:
ALTER TABLE users ADD COLUMN IF NOT EXISTS phone VARCHAR(20) DEFAULT NULL AFTER email;
ALTER TABLE users ADD COLUMN IF NOT EXISTS security_question VARCHAR(150) DEFAULT NULL AFTER password_hash;
ALTER TABLE users ADD COLUMN IF NOT EXISTS security_answer_hash VARCHAR(255) DEFAULT NULL AFTER security_question;
ALTER TABLE trips ADD COLUMN IF NOT EXISTS smoking_allowed TINYINT(1) DEFAULT 0;
ALTER TABLE trips ADD COLUMN IF NOT EXISTS luggage_size VARCHAR(20) DEFAULT 'small';
ALTER TABLE trips ADD COLUMN IF NOT EXISTS pets_allowed TINYINT(1) DEFAULT 0;
ALTER TABLE trips ADD COLUMN IF NOT EXISTS is_completed TINYINT(1) DEFAULT 0;
ALTER TABLE trips ADD COLUMN IF NOT EXISTS completion_notified TINYINT(1) DEFAULT 0;