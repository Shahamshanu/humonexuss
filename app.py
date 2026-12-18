import base64
import json
import math
import os
import secrets
import smtplib
import socket
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from functools import wraps

from flask import (
    Flask,
    has_request_context,
    jsonify,
    make_response,
    render_template,
    request,
    send_from_directory,
)
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from flask_sqlalchemy import SQLAlchemy
from markupsafe import escape
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

# ---------------------------------------------------------------------------
# Application & Database Configuration
# ---------------------------------------------------------------------------

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DEFAULT_SQLITE_URI = f"sqlite:///{os.path.join(BASE_DIR, 'humonexus.db')}"

KERALA_DISTRICTS = [
    "Thiruvananthapuram",
    "Kollam",
    "Pathanamthitta",
    "Alappuzha",
    "Kottayam",
    "Idukki",
    "Ernakulam",
    "Thrissur",
    "Palakkad",
    "Malappuram",
    "Kozhikode",
    "Wayanad",
    "Kannur",
    "Kasaragod",
]
BLOOD_GROUPS = ["A+", "A-", "B+", "B-", "O+", "O-", "AB+", "AB-"]
BLOOD_COMPATIBILITY_MAP = {
    "O-": ["O-"],
    "O+": ["O+", "O-"],
    "A-": ["A-", "O-"],
    "A+": ["A+", "A-", "O+", "O-"],
    "B-": ["B-", "O-"],
    "B+": ["B+", "B-", "O+", "O-"],
    "AB-": ["AB-", "A-", "B-", "O-"],
    "AB+": ["AB+", "AB-", "A+", "A-", "B+", "B-", "O+", "O-"],
}
USER_ROLES = ["admin", "doctor", "nurse", "patient"]
SURGEON_STATUSES = ["Available", "In Surgery", "On Call"]
SOS_URGENCIES = [
    "Critical — Within 1 Hour",
    "Urgent — Within 3 Hours",
    "Scheduled Surgery",
    "Critical - Immediate",
    "Urgent - Within 2 Hrs",
    "Scheduled",
]
SOS_PUBLIC_URGENCIES = [
    "Critical — Within 1 Hour",
    "Urgent — Within 3 Hours",
    "Scheduled Surgery",
]
SOS_STATUSES = [
    "Pending Verification",
    "Broadcasted",
    "Verified & Dispatched",
    "Donor En Route",
    "Fulfilled",
]
ORGAN_TYPES = ["Kidney", "Liver", "Heart", "Cornea", "Lungs"]
ORGAN_STATUSES = ["Active Pledge", "Matched"]
DONOR_COOLDOWN_DAYS = 90

KERALA_DISTRICT_COORDS = {
    "Thiruvananthapuram": (8.5241, 76.9366),
    "Kollam": (8.8932, 76.6141),
    "Pathanamthitta": (9.2648, 76.7870),
    "Alappuzha": (9.4981, 76.3388),
    "Kottayam": (9.5916, 76.5222),
    "Idukki": (9.8494, 76.9700),
    "Ernakulam": (9.9816, 76.2999),
    "Thrissur": (10.5276, 76.2144),
    "Palakkad": (10.7867, 76.6548),
    "Malappuram": (11.0510, 76.0711),
    "Kozhikode": (11.2588, 75.7804),
    "Wayanad": (11.6854, 76.1320),
    "Kannur": (11.8745, 75.3704),
    "Kasaragod": (12.4996, 74.9869),
}


def calculate_distance_km(lat1, lon1, lat2, lon2):
    """Calculate great-circle Haversine distance in kilometers between two GPS points."""
    if None in (lat1, lon1, lat2, lon2):
        return None
    r_km = 6371.0
    phi1, phi2 = math.radians(float(lat1)), math.radians(float(lat2))
    d_phi = math.radians(float(lat2) - float(lat1))
    d_lam = math.radians(float(lon2) - float(lon1))
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * (math.sin(d_lam / 2.0) ** 2)
    )
    a = min(1.0, max(0.0, a))
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return round(r_km * c, 1)


def estimate_travel_minutes(distance_km):
    """Estimate emergency road travel time in minutes (~38 km/h Kerala average)."""
    if distance_km is None:
        return None
    return max(5, int(round((float(distance_km) / 38.0) * 60.0)))


def deterministic_district_offset(district, seed_text):
    """Generate a small deterministic coordinate offset within ~6 km around district center."""
    base_lat, base_lon = KERALA_DISTRICT_COORDS.get(district, (10.8505, 76.2711))
    h = sum(ord(ch) * (idx + 1) for idx, ch in enumerate(str(seed_text or district)))
    lat_off = ((h % 100) - 50) * 0.0012
    lon_off = (((h // 100) % 100) - 50) * 0.0012
    return round(base_lat + lat_off, 5), round(base_lon + lon_off, 5)


def utc_now():
    """Return current UTC timestamp as a naive datetime for consistent DB storage."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def resolve_database_uri():
    """Use DATABASE_URL for PostgreSQL when set, otherwise default to local SQLite."""
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql://", 1)
    return db_url or DEFAULT_SQLITE_URI


app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
app.config["SECRET_KEY"] = os.environ.get(
    "SECRET_KEY", "humonexus-kerala-emergency-grid-dev-key"
)
app.config["SQLALCHEMY_DATABASE_URI"] = resolve_database_uri()
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (
    os.environ.get("SESSION_COOKIE_SECURE", "").strip().lower() == "true"
)

db = SQLAlchemy(app)
login_manager = LoginManager(app)


@login_manager.unauthorized_handler
def handle_unauthorized():
    """Return JSON 401 instead of HTML redirect for unauthorized API calls."""
    return jsonify({"error": "Authentication required"}), 401


# ---------------------------------------------------------------------------
# Relational SQLAlchemy Models
# ---------------------------------------------------------------------------


class Hospital(db.Model):
    """Hospital facility with surgical readiness, ICU capacity, and transplant license."""

    __tablename__ = "hospital"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False)
    district = db.Column(db.String(50), nullable=False, index=True)
    address = db.Column(db.String(255), nullable=False)
    contact_number = db.Column(db.String(30), nullable=False)
    icu_beds_available = db.Column(db.Integer, nullable=False, default=0)
    ot_rooms_ready = db.Column(db.Integer, nullable=False, default=0)
    ventilators_available = db.Column(db.Integer, nullable=False, default=0)
    nurses_on_duty = db.Column(db.Integer, nullable=False, default=0)
    surgeons_on_duty = db.Column(db.Integer, nullable=False, default=0)
    surgeon_status = db.Column(db.String(30), nullable=False, default="Available")
    is_organ_transplant_licensed = db.Column(db.Boolean, nullable=False, default=False)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)

    blood_inventories = db.relationship(
        "BloodInventory",
        back_populates="hospital",
        cascade="all, delete-orphan",
        lazy=True,
    )
    staff = db.relationship("User", back_populates="hospital", lazy=True)

    def blood_stock_map(self):
        stock = {group: 0 for group in BLOOD_GROUPS}
        for entry in self.blood_inventories:
            stock[entry.blood_group] = entry.units_available
        return stock

    def to_dict(self):
        stock_map = self.blood_stock_map()
        return {
            "id": self.id,
            "name": self.name,
            "district": self.district,
            "address": self.address,
            "contact_number": self.contact_number,
            "icu_beds_available": self.icu_beds_available,
            "ot_rooms_ready": self.ot_rooms_ready,
            "ventilators_available": self.ventilators_available,
            "nurses_on_duty": self.nurses_on_duty,
            "surgeons_on_duty": self.surgeons_on_duty,
            "surgeon_status": self.surgeon_status,
            "is_organ_transplant_licensed": self.is_organ_transplant_licensed,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "blood_inventory": stock_map,
            "total_blood_units": sum(stock_map.values()),
        }


class User(UserMixin, db.Model):
    """System user covering admin, doctor, nurse, and patient/donor roles."""

    __tablename__ = "user"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    phone = db.Column(db.String(20), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="patient", index=True)
    blood_group = db.Column(db.String(5), nullable=True)
    district = db.Column(db.String(50), nullable=False)
    hospital_id = db.Column(db.Integer, db.ForeignKey("hospital.id"), nullable=True)
    last_donation_date = db.Column(db.Date, nullable=True)
    availability_window = db.Column(
        db.String(80), nullable=False, default="24/7 Emergency"
    )
    is_available_now = db.Column(db.Boolean, nullable=False, default=True)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)

    hospital = db.relationship("Hospital", back_populates="staff", lazy=True)

    def set_password(self, raw_password):
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password):
        return check_password_hash(self.password_hash, raw_password)

    def donor_cooldown_info(self):
        """Calculate 90-day blood donation cooldown eligibility."""
        if self.last_donation_date is None:
            return True, None, 0
        days_since = (date.today() - self.last_donation_date).days
        if days_since >= DONOR_COOLDOWN_DAYS:
            return True, days_since, 0
        return False, days_since, max(0, DONOR_COOLDOWN_DAYS - days_since)

    def to_dict(self, include_contact=True):
        is_eligible, days_since, days_remaining = self.donor_cooldown_info()
        data = {
            "id": self.id,
            "name": self.name,
            "email": self.email,
            "role": self.role,
            "blood_group": self.blood_group,
            "district": self.district,
            "hospital_id": self.hospital_id,
            "hospital_name": self.hospital.name if self.hospital else None,
            "last_donation_date": (
                self.last_donation_date.isoformat() if self.last_donation_date else None
            ),
            "is_eligible_donor": is_eligible,
            "days_since_last_donation": days_since,
            "cooldown_days_remaining": days_remaining,
            "availability_window": self.availability_window or "24/7 Emergency",
            "is_available_now": bool(self.is_available_now),
            "latitude": self.latitude,
            "longitude": self.longitude,
        }
        if include_contact:
            data["phone"] = self.phone
        return data


class BloodInventory(db.Model):
    """Per-hospital unit count for each blood group."""

    __tablename__ = "blood_inventory"
    __table_args__ = (
        db.UniqueConstraint("hospital_id", "blood_group", name="uq_hospital_blood_group"),
    )

    id = db.Column(db.Integer, primary_key=True)
    hospital_id = db.Column(db.Integer, db.ForeignKey("hospital.id"), nullable=False)
    blood_group = db.Column(db.String(5), nullable=False)
    units_available = db.Column(db.Integer, nullable=False, default=0)
    last_updated = db.Column(db.DateTime, nullable=False, default=utc_now)

    hospital = db.relationship("Hospital", back_populates="blood_inventories")

    def to_dict(self):
        return {
            "id": self.id,
            "hospital_id": self.hospital_id,
            "blood_group": self.blood_group,
            "units_available": self.units_available,
            "last_updated": self.last_updated.isoformat(),
        }


class EmergencySOS(db.Model):
    """Urgent blood request broadcast with biker rapid-response alert tracking."""

    __tablename__ = "emergency_sos"

    id = db.Column(db.Integer, primary_key=True)
    tracking_code = db.Column(db.String(32), unique=True, nullable=True, index=True)
    response_token = db.Column(db.String(48), unique=True, nullable=True, index=True)
    patient_name = db.Column(db.String(120), nullable=False)
    blood_group = db.Column(db.String(5), nullable=False)
    units_needed = db.Column(db.Integer, nullable=False, default=1)
    urgency = db.Column(db.String(40), nullable=False)
    district = db.Column(db.String(50), nullable=False)
    hospital_name = db.Column(db.String(150), nullable=False)
    contact_phone = db.Column(db.String(20), nullable=False)
    biker_network_alerted = db.Column(db.Boolean, nullable=False, default=True)
    status = db.Column(
        db.String(40), nullable=False, default="Pending Verification"
    )
    accepted_donor_name = db.Column(db.String(120), nullable=True)
    accepted_eta_minutes = db.Column(db.Integer, nullable=True)
    accepted_at = db.Column(db.DateTime, nullable=True)
    user_latitude = db.Column(db.Float, nullable=True)
    user_longitude = db.Column(db.Float, nullable=True)
    user_location_label = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    def urgency_window_minutes(self):
        if self.urgency.startswith("Critical"):
            return 60
        if self.urgency.startswith("Urgent"):
            return 180
        return 1440

    def to_dict(self, include_response_token=False):
        code = self.tracking_code or f"HNX-SOS-{100 + (self.id or 0)}"
        deadline = self.created_at + timedelta(minutes=self.urgency_window_minutes())
        payload = {
            "id": self.id,
            "tracking_code": code,
            "patient_name": self.patient_name,
            "blood_group": self.blood_group,
            "units_needed": self.units_needed,
            "urgency": self.urgency,
            "district": self.district,
            "hospital_name": self.hospital_name,
            "contact_phone": self.contact_phone,
            "biker_network_alerted": self.biker_network_alerted,
            "status": self.status,
            "accepted_donor_name": self.accepted_donor_name,
            "accepted_eta_minutes": self.accepted_eta_minutes,
            "accepted_at": self.accepted_at.isoformat() if self.accepted_at else None,
            "user_latitude": self.user_latitude,
            "user_longitude": self.user_longitude,
            "user_location_label": self.user_location_label,
            "golden_hour_deadline": deadline.isoformat() + "Z",
            "urgency_window_minutes": self.urgency_window_minutes(),
            "created_at": self.created_at.isoformat() + "Z",
        }
        if include_response_token and self.response_token:
            payload["response_token"] = self.response_token
            payload["response_path"] = f"/sos/respond/{self.response_token}"
        return payload


class OrganRegistry(db.Model):
    """Organ donor pledges and doctor-approved transplant matches."""

    __tablename__ = "organ_registry"

    id = db.Column(db.Integer, primary_key=True)
    donor_name = db.Column(db.String(120), nullable=False)
    blood_group = db.Column(db.String(5), nullable=False)
    organ_type = db.Column(db.String(30), nullable=False)
    district = db.Column(db.String(50), nullable=False)
    consent_verified = db.Column(db.Boolean, nullable=False, default=False)
    status = db.Column(db.String(30), nullable=False, default="Active Pledge")

    def to_dict(self):
        return {
            "id": self.id,
            "donor_name": self.donor_name,
            "blood_group": self.blood_group,
            "organ_type": self.organ_type,
            "district": self.district,
            "consent_verified": self.consent_verified,
            "status": self.status,
        }

    def to_public_dict(self):
        """Privacy-first projection: never expose personal donor names or contact info publicly."""
        return {
            "id": self.id,
            "pledge_ref": f"HNX-ORG-{100 + self.id}",
            "blood_group": self.blood_group,
            "organ_type": self.organ_type,
            "district": self.district,
            "consent_verified": self.consent_verified,
            "status": self.status,
            "routed_to": "Verified Kerala K-SOTTO Transplant Hospital",
        }


class AuditLog(db.Model):
    """Persistent operational audit trail for admin monitoring."""

    __tablename__ = "audit_log"

    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    actor_email = db.Column(db.String(120), nullable=False)
    actor_role = db.Column(db.String(20), nullable=False)
    action = db.Column(db.String(80), nullable=False)
    target_type = db.Column(db.String(50), nullable=True)
    target_id = db.Column(db.Integer, nullable=True)
    details = db.Column(db.String(500), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    def to_dict(self):
        return {
            "id": self.id,
            "actor_id": self.actor_id,
            "actor_email": self.actor_email,
            "actor_role": self.actor_role,
            "action": self.action,
            "target_type": self.target_type,
            "target_id": self.target_id,
            "details": self.details,
            "created_at": self.created_at.isoformat(),
        }


class AdminNotification(db.Model):
    """Real-time notification record persisted when Doctor or Nurse performs an update."""

    __tablename__ = "admin_notification"

    id = db.Column(db.Integer, primary_key=True)
    actor_name = db.Column(db.String(120), nullable=False)
    actor_role = db.Column(db.String(20), nullable=False, index=True)
    hospital_name = db.Column(db.String(150), nullable=False)
    action_summary = db.Column(db.String(500), nullable=False)
    category = db.Column(db.String(60), nullable=False, default="Staff Update")
    is_read_by_admin = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    def to_dict(self):
        return {
            "id": self.id,
            "actor_name": self.actor_name,
            "actor_role": self.actor_role,
            "hospital_name": self.hospital_name,
            "action_summary": self.action_summary,
            "category": self.category,
            "is_read_by_admin": self.is_read_by_admin,
            "timestamp": self.created_at.isoformat() + "Z",
        }


def record_admin_notification(actor, hospital_name, action_summary, category="Staff Update"):
    """Persist an unread notification for Admin whenever a Doctor or Nurse makes an update."""
    if not actor or actor.role not in ("doctor", "nurse"):
        return
    clean_name = (actor.name or "").strip()
    if actor.role == "doctor" and not clean_name.lower().startswith("dr"):
        display_name = f"Dr. {clean_name}"
    elif actor.role == "nurse" and not clean_name.lower().startswith("nurse"):
        display_name = f"Nurse {clean_name}"
    else:
        display_name = clean_name
    db.session.add(
        AdminNotification(
            actor_name=display_name[:120],
            actor_role=actor.role,
            hospital_name=(hospital_name or "Kerala Network")[:150],
            action_summary=action_summary[:500],
            category=category[:60],
            is_read_by_admin=False,
        )
    )


class DispatchLog(db.Model):
    """Tracks automated Email & SMS emergency alerts dispatched to matched donors."""

    __tablename__ = "dispatch_log"

    id = db.Column(db.Integer, primary_key=True)
    sos_id = db.Column(db.Integer, db.ForeignKey("emergency_sos.id"), nullable=False, index=True)
    donor_name = db.Column(db.String(120), nullable=False)
    channel = db.Column(db.String(20), nullable=False)
    recipient = db.Column(db.String(120), nullable=False)
    status = db.Column(db.String(120), nullable=False)
    timestamp = db.Column(db.DateTime, nullable=False, default=utc_now)

    def to_dict(self):
        return {
            "id": self.id,
            "sos_id": self.sos_id,
            "donor_name": self.donor_name,
            "channel": self.channel,
            "recipient": self.recipient,
            "status": self.status,
            "timestamp": self.timestamp.isoformat(),
        }


@login_manager.user_loader
def load_user(user_id):
    try:
        return db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Helpers & RBAC Decorator
# ---------------------------------------------------------------------------


def role_required(*allowed_roles):
    """Enforce session authentication and role membership, returning 401/403 JSON."""

    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                return jsonify({"error": "Authentication required"}), 401
            if current_user.role not in allowed_roles:
                return (
                    jsonify(
                        {
                            "error": "Forbidden: insufficient role permissions",
                            "required_roles": list(allowed_roles),
                            "current_role": current_user.role,
                        }
                    ),
                    403,
                )
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def record_audit(action, details, target_type=None, target_id=None, actor=None):
    """Write an audit entry inside the current database transaction."""
    user = actor
    if user is None and has_request_context() and current_user and current_user.is_authenticated:
        user = current_user
    entry = AuditLog(
        actor_id=user.id if user else None,
        actor_email=user.email if user else "system@humonexus.in",
        actor_role=user.role if user else "system",
        action=action,
        target_type=target_type,
        target_id=target_id,
        details=details[:500],
    )
    db.session.add(entry)


def parse_non_negative_int(value, field_name):
    """Parse an integer >= 0 or raise ValueError with a clear message."""
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be an integer") from exc
    if parsed < 0:
        raise ValueError(f"{field_name} must be 0 or greater")
    return parsed


def parse_positive_int(value, field_name):
    """Parse an integer >= 1 or raise ValueError with a clear message."""
    parsed = parse_non_negative_int(value, field_name)
    if parsed < 1:
        raise ValueError(f"{field_name} must be at least 1")
    return parsed


def parse_iso_date(raw_date):
    """Parse YYYY-MM-DD into a date object or return None."""
    if not raw_date:
        return None
    if isinstance(raw_date, date):
        return raw_date
    try:
        return date.fromisoformat(str(raw_date).strip())
    except ValueError as exc:
        raise ValueError("last_donation_date must be in YYYY-MM-DD format") from exc


def resolve_staff_hospital(payload):
    """Resolve and verify the assigned hospital for a nurse or doctor."""
    requested_hospital_id = payload.get("hospital_id")
    if requested_hospital_id is not None:
        try:
            requested_hospital_id = int(requested_hospital_id)
        except (TypeError, ValueError):
            return None, (jsonify({"error": "Invalid hospital_id"}), 400)
        if current_user.hospital_id and requested_hospital_id != current_user.hospital_id:
            return (
                None,
                (
                    jsonify(
                        {
                            "error": "Forbidden: you can only update your assigned hospital"
                        }
                    ),
                    403,
                ),
            )
        hospital_id = requested_hospital_id
    else:
        hospital_id = current_user.hospital_id

    if not hospital_id:
        return (
            None,
            (jsonify({"error": "No hospital assigned to this staff account"}), 400),
        )

    hospital = db.session.get(Hospital, hospital_id)
    if not hospital:
        return None, (jsonify({"error": "Assigned hospital not found"}), 404)
    return hospital, None


def get_json_payload():
    """Return parsed JSON dictionary safely."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------------------
# Frontend Entrypoint
# ---------------------------------------------------------------------------


@app.route("/")
def index():
    """Serve the public, zero-login HUMONEXUS Kerala emergency services homepage."""
    return render_template("index.html")


@app.route("/staff")
def staff_portal():
    """Serve the dedicated Hospital & Staff Portal (Admin, Doctor, Nurse)."""
    return render_template("staff.html")


@app.route("/manifest.webmanifest")
def pwa_manifest():
    """Serve the Web App Manifest for iOS, Android, Windows, and Linux PWA install."""
    resp = make_response(
        send_from_directory(
            os.path.join(BASE_DIR, "static"),
            "manifest.webmanifest",
            mimetype="application/manifest+json",
        )
    )
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@app.route("/sw.js")
def pwa_service_worker():
    """Serve the root-scoped Service Worker for cross-platform PWA support."""
    resp = make_response(
        send_from_directory(
            os.path.join(BASE_DIR, "static"),
            "sw.js",
            mimetype="application/javascript",
        )
    )
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


# ---------------------------------------------------------------------------
# Session Authentication Endpoints
# ---------------------------------------------------------------------------


@app.route("/api/login", methods=["POST"])
def api_login():
    data = get_json_payload()
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))

    if not email or not password:
        return jsonify({"error": "Email and password are required"}), 400

    user = User.query.filter_by(email=email).first()
    if not user or not user.check_password(password):
        return jsonify({"error": "Invalid email or password"}), 401

    login_user(user)
    record_audit(
        action="USER_LOGIN",
        details=f"Session started for {user.email} ({user.role})",
        target_type="User",
        target_id=user.id,
        actor=user,
    )
    db.session.commit()
    return jsonify({"message": "Login successful", "user": user.to_dict()})


@app.route("/api/register", methods=["POST"])
def api_register():
    data = get_json_payload()
    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    phone = str(data.get("phone", "")).strip()
    password = str(data.get("password", ""))
    district = str(data.get("district", "")).strip()
    blood_group = str(data.get("blood_group", "")).strip().upper() or None
    requested_role = str(data.get("role", "patient")).strip().lower() or "patient"

    if not name or not email or not phone or not password or not district:
        return (
            jsonify(
                {
                    "error": "name, email, phone, password, and district are required"
                }
            ),
            400,
        )

    if district not in KERALA_DISTRICTS:
        return (
            jsonify(
                {
                    "error": f"district must be one of: {', '.join(KERALA_DISTRICTS)}"
                }
            ),
            400,
        )

    if blood_group and blood_group not in BLOOD_GROUPS:
        return (
            jsonify(
                {"error": f"blood_group must be one of: {', '.join(BLOOD_GROUPS)}"}
            ),
            400,
        )

    if requested_role not in USER_ROLES:
        return jsonify({"error": "Invalid role requested"}), 400

    # Prevent privilege escalation via self-registration; only admins may register staff/admin accounts.
    if requested_role != "patient" and not (
        current_user.is_authenticated and current_user.role == "admin"
    ):
        return (
            jsonify(
                {
                    "error": "Public registration only creates patient/donor accounts. Contact an admin for staff roles."
                }
            ),
            403,
        )

    if User.query.filter_by(email=email).first():
        return jsonify({"error": "An account with this email already exists"}), 409

    try:
        last_donation_date = parse_iso_date(data.get("last_donation_date"))
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    hospital_id = data.get("hospital_id")
    if hospital_id is not None and hospital_id != "":
        try:
            hospital_id = int(hospital_id)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid hospital_id"}), 400
        if not db.session.get(Hospital, hospital_id):
            return jsonify({"error": "Selected hospital does not exist"}), 404
    else:
        hospital_id = None

    user = User(
        name=name,
        email=email,
        phone=phone,
        role=requested_role,
        blood_group=blood_group,
        district=district,
        hospital_id=hospital_id,
        last_donation_date=last_donation_date,
    )
    user.set_password(password)
    db.session.add(user)
    db.session.flush()

    record_audit(
        action="USER_REGISTERED",
        details=f"Registered {user.role} account {user.email} in {user.district}",
        target_type="User",
        target_id=user.id,
        actor=current_user if current_user.is_authenticated else user,
    )
    db.session.commit()

    if not current_user.is_authenticated:
        login_user(user)

    return (
        jsonify({"message": "Registration successful", "user": user.to_dict()}),
        201,
    )


@app.route("/api/logout", methods=["POST"])
@login_required
def api_logout():
    record_audit(
        action="USER_LOGOUT",
        details=f"Session ended for {current_user.email}",
        target_type="User",
        target_id=current_user.id,
    )
    db.session.commit()
    logout_user()
    return jsonify({"message": "Logged out successfully"})


@app.route("/api/me", methods=["GET"])
def api_me():
    if not current_user.is_authenticated:
        return jsonify({"authenticated": False, "error": "Authentication required"}), 401
    return jsonify({"authenticated": True, "user": current_user.to_dict()})


# ---------------------------------------------------------------------------
# Public / All-Role Dashboard Endpoint
# ---------------------------------------------------------------------------


@app.route("/api/dashboard-data", methods=["GET"])
def api_dashboard_data():
    district_filter = request.args.get("district", "").strip()
    blood_group_filter = request.args.get("blood_group", "").strip().upper()

    hospitals_query = Hospital.query.order_by(Hospital.district, Hospital.name)
    if district_filter and district_filter in KERALA_DISTRICTS:
        hospitals_query = hospitals_query.filter_by(district=district_filter)
    hospitals = hospitals_query.all()

    # Aggregated blood stock across all hospitals (and filtered subset)
    all_hospitals = Hospital.query.order_by(Hospital.district, Hospital.name).all()
    blood_stock_by_group = {group: 0 for group in BLOOD_GROUPS}
    blood_stock_by_district = {
        dist: {group: 0 for group in BLOOD_GROUPS} for dist in KERALA_DISTRICTS
    }

    for hosp in all_hospitals:
        for inv in hosp.blood_inventories:
            blood_stock_by_group[inv.blood_group] = (
                blood_stock_by_group.get(inv.blood_group, 0) + inv.units_available
            )
            if hosp.district in blood_stock_by_district:
                blood_stock_by_district[hosp.district][inv.blood_group] += (
                    inv.units_available
                )

    for dist, group_map in blood_stock_by_district.items():
        group_map["total_units"] = sum(group_map[g] for g in BLOOD_GROUPS)

    # Active SOS alerts (all non-fulfilled first, plus full list for visibility)
    urgency_rank = {
        "Critical — Within 1 Hour": 0,
        "Critical - Immediate": 0,
        "Urgent — Within 3 Hours": 1,
        "Urgent - Within 2 Hrs": 1,
        "Scheduled Surgery": 2,
        "Scheduled": 2,
    }
    sos_query = EmergencySOS.query
    if district_filter and district_filter in KERALA_DISTRICTS:
        sos_query = sos_query.filter_by(district=district_filter)
    if blood_group_filter and blood_group_filter in BLOOD_GROUPS:
        sos_query = sos_query.filter_by(blood_group=blood_group_filter)

    sos_records = sos_query.order_by(EmergencySOS.created_at.desc()).all()
    sos_records.sort(
        key=lambda s: (
            1 if s.status == "Fulfilled" else 0,
            urgency_rank.get(s.urgency, 9),
        )
    )
    active_sos = [s.to_dict() for s in sos_records if s.status != "Fulfilled"]
    all_sos = [s.to_dict() for s in sos_records]

    # Verified eligible blood donors (filtering out donors within 90-day cooldown)
    donor_query = User.query.filter(
        User.role == "patient", User.blood_group.isnot(None)
    )
    if district_filter and district_filter in KERALA_DISTRICTS:
        donor_query = donor_query.filter_by(district=district_filter)
    if blood_group_filter and blood_group_filter in BLOOD_GROUPS:
        donor_query = donor_query.filter_by(blood_group=blood_group_filter)

    all_donors = donor_query.order_by(User.name).all()
    eligible_donors = []
    cooldown_donors = []
    for donor in all_donors:
        donor_dict = donor.to_dict(include_contact=True)
        if donor_dict["is_eligible_donor"]:
            eligible_donors.append(donor_dict)
        else:
            cooldown_donors.append(donor_dict)

    # Organ transplant centers & privacy-first registry (no personal donor info exposed)
    transplant_centers = [
        h.to_dict() for h in all_hospitals if h.is_organ_transplant_licensed
    ]
    organ_query = OrganRegistry.query
    if district_filter and district_filter in KERALA_DISTRICTS:
        organ_query = organ_query.filter_by(district=district_filter)
    if blood_group_filter and blood_group_filter in BLOOD_GROUPS:
        organ_query = organ_query.filter_by(blood_group=blood_group_filter)
    is_staff_user = (
        has_request_context()
        and current_user
        and current_user.is_authenticated
        and current_user.role in ("admin", "doctor")
    )
    organ_rows = organ_query.order_by(OrganRegistry.id.desc()).all()
    organ_registry = [
        o.to_dict() if is_staff_user else o.to_public_dict() for o in organ_rows
    ]

    return jsonify(
        {
            "kerala_districts": KERALA_DISTRICTS,
            "blood_groups": BLOOD_GROUPS,
            "blood_compatibility_map": BLOOD_COMPATIBILITY_MAP,
            "sos_urgencies": SOS_PUBLIC_URGENCIES,
            "cooldown_policy_days": DONOR_COOLDOWN_DAYS,
            "blood_stock_by_group": blood_stock_by_group,
            "blood_stock_by_district": blood_stock_by_district,
            "hospitals": [h.to_dict() for h in hospitals],
            "active_sos": active_sos,
            "all_sos": all_sos,
            "eligible_donors": eligible_donors,
            "cooldown_donors": cooldown_donors,
            "donor_stats": {
                "total_registered_donors": len(all_donors),
                "eligible_count": len(eligible_donors),
                "in_cooldown_count": len(cooldown_donors),
            },
            "organ_transplant_centers": transplant_centers,
            "organ_registry": organ_registry,
            "summary": {
                "total_blood_units": sum(blood_stock_by_group.values()),
                "total_hospitals": len(all_hospitals),
                "total_icu_beds": sum(h.icu_beds_available for h in all_hospitals),
                "total_ot_rooms_ready": sum(h.ot_rooms_ready for h in all_hospitals),
                "total_ventilators": sum(h.ventilators_available for h in all_hospitals),
                "active_sos_count": len(active_sos),
                "eligible_donors_count": len(eligible_donors),
                "transplant_centers_count": len(transplant_centers),
                "active_organ_pledges_count": sum(
                    1 for o in organ_registry if o["status"] == "Active Pledge"
                ),
            },
        }
    )


# ---------------------------------------------------------------------------
# Emergency Dispatch Helpers (Gmail SMTP & Twilio / Gateway Fallback)
# ---------------------------------------------------------------------------


def send_emergency_email(to_email, donor_name, sos_details, accept_url=""):
    """Send urgent HTML + plain-text blood SOS alert via Gmail SMTP (TLS) or simulate safely."""
    mail_user = os.environ.get("MAIL_USERNAME", "").strip()
    mail_pass = os.environ.get("MAIL_PASSWORD", "").strip()
    if not mail_user or not mail_pass:
        return "Simulated (Configure Gmail App Password)"

    msg = EmailMessage()
    msg["Subject"] = (
        f"[HUMONEXUS URGENT SOS {sos_details.get('tracking_code', '')}] "
        f"{sos_details['blood_group']} Blood Needed at "
        f"{sos_details['hospital_name']} ({sos_details['district']})"
    )
    msg["From"] = mail_user
    msg["To"] = to_email

    plain_body = (
        f"Dear {donor_name},\n\n"
        f"URGENT BLOOD SOS ALERT — HUMONEXUS KERALA NETWORK\n"
        f"- SOS Tracking ID: {sos_details.get('tracking_code', 'N/A')}\n"
        f"- Patient: {sos_details['patient_name']}\n"
        f"- Blood Group: {sos_details['blood_group']} ({sos_details['units_needed']} units)\n"
        f"- Urgency: {sos_details['urgency']}\n"
        f"- Hospital: {sos_details['hospital_name']}, {sos_details['district']}\n"
        f"- Requester Contact Phone: {sos_details['contact_phone']}\n\n"
        f"One-Tap Accept & Confirm ETA (I'm On My Way): {accept_url}\n"
        f"Quick Call: tel:{sos_details['contact_phone']}\n\n"
        f"Please respond immediately if you are available to donate.\n"
        f"— HUMONEXUS Kerala Emergency Grid"
    )
    msg.set_content(plain_body)

    accept_btn_html = (
        f'<a href="{accept_url}" style="display:inline-block;background:#E11D48;color:#ffffff;'
        f'text-decoration:none;padding:10px 18px;border-radius:8px;font-weight:700;margin-right:10px;">'
        f"Accept &amp; Confirm ETA (I'm On My Way)</a>"
        if accept_url
        else ""
    )

    html_body = f"""
    <div style="font-family:Inter,Arial,sans-serif;max-width:560px;margin:0 auto;border:1px solid #e2e8f0;border-radius:12px;overflow:hidden;">
      <div style="background:#0B192C;color:#ffffff;padding:16px 20px;border-bottom:3px solid #E11D48;">
        <div style="font-size:11px;letter-spacing:1px;color:#5eead4;font-weight:700;">HUMONEXUS KERALA EMERGENCY NETWORK &bull; {sos_details.get('tracking_code', '')}</div>
        <h2 style="margin:4px 0 0;font-size:18px;">URGENT {sos_details['blood_group']} BLOOD SOS</h2>
      </div>
      <div style="padding:20px;background:#ffffff;color:#0f172a;font-size:14px;line-height:1.6;">
        <p>Dear <strong>{donor_name}</strong>,</p>
        <p>An urgent blood request matches your blood group and availability:</p>
        <table style="width:100%;border-collapse:collapse;margin:12px 0;font-size:13px;">
          <tr><td style="padding:6px 0;color:#475569;">Tracking ID</td><td><strong>{sos_details.get('tracking_code', 'N/A')}</strong></td></tr>
          <tr><td style="padding:6px 0;color:#475569;">Patient</td><td><strong>{sos_details['patient_name']}</strong></td></tr>
          <tr><td style="padding:6px 0;color:#475569;">Blood Needed</td><td><strong style="color:#E11D48;">{sos_details['blood_group']} ({sos_details['units_needed']} units)</strong></td></tr>
          <tr><td style="padding:6px 0;color:#475569;">Urgency</td><td><strong>{sos_details['urgency']}</strong></td></tr>
          <tr><td style="padding:6px 0;color:#475569;">Hospital Location</td><td><strong>{sos_details['hospital_name']}, {sos_details['district']}</strong></td></tr>
          <tr><td style="padding:6px 0;color:#475569;">Requester Phone</td><td><strong>{sos_details['contact_phone']}</strong></td></tr>
        </table>
        <p style="margin-top:16px;">
          {accept_btn_html}
          <a href="tel:{sos_details['contact_phone']}" style="display:inline-block;background:#0d9488;color:#ffffff;text-decoration:none;padding:10px 18px;border-radius:8px;font-weight:700;">Call Requester Now ({sos_details['contact_phone']})</a>
        </p>
      </div>
    </div>
    """
    msg.add_alternative(html_body, subtype="html")

    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=10) as server:
            server.starttls()
            server.login(mail_user, mail_pass)
            server.send_message(msg)
        return "Sent via Gmail SMTP"
    except Exception as exc:
        return f"SMTP Error: {str(exc)[:80]}"


def send_emergency_sms(to_phone, message):
    """Send urgent SMS via Twilio REST API if configured, or queue via gateway."""
    sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
    token = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
    from_num = os.environ.get("TWILIO_PHONE_NUMBER", "").strip()
    if not sid or not token or not from_num:
        return "Dispatched via Gateway Queue"

    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    payload = urllib.parse.urlencode(
        {"To": to_phone, "From": from_num, "Body": message}
    ).encode("utf-8")
    auth_bytes = base64.b64encode(f"{sid}:{token}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Basic {auth_bytes}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            if 200 <= resp.status < 300:
                return "Sent via Twilio SMS"
    except Exception:
        pass
    return "Dispatched via Gateway Queue"


# ---------------------------------------------------------------------------
# Public Emergency SOS & Biker/Donor Endpoints
# ---------------------------------------------------------------------------


def resolve_reference_coords(district, hospital_name="", user_lat=None, user_lon=None):
    """Resolve reference coordinates from live GPS, admitted hospital, or Kerala district center."""
    try:
        if user_lat is not None and user_lon is not None and str(user_lat).strip() != "" and str(user_lon).strip() != "":
            return float(user_lat), float(user_lon), "Live GPS"
    except (TypeError, ValueError):
        pass
    if hospital_name:
        hosp = Hospital.query.filter(Hospital.name.ilike(f"%{hospital_name}%")).first()
        if hosp and hosp.latitude is not None and hosp.longitude is not None:
            return hosp.latitude, hosp.longitude, hosp.name
    lat, lon = KERALA_DISTRICT_COORDS.get(district, (10.8505, 76.2711))
    return lat, lon, district or "Kerala"


def rank_nearest_donors_and_hospitals(blood_group, district, ref_lat, ref_lon):
    """Rank compatible eligible donors and positive-stock hospitals strictly by Haversine distance."""
    compatible_groups = BLOOD_COMPATIBILITY_MAP.get(blood_group, [blood_group])
    candidate_donors = User.query.filter(
        User.role == "patient",
        User.is_available_now.is_(True),
        User.blood_group.in_(compatible_groups),
    ).all()

    donor_entries = []
    for d in candidate_donors:
        if not d.donor_cooldown_info()[0]:
            continue
        d_lat = d.latitude
        d_lon = d.longitude
        if d_lat is None or d_lon is None:
            d_lat, d_lon = deterministic_district_offset(d.district, d.email)
        dist_km = calculate_distance_km(ref_lat, ref_lon, d_lat, d_lon)
        eta_min = estimate_travel_minutes(dist_km)
        is_exact = d.blood_group == blood_group
        donor_entries.append((is_exact, dist_km if dist_km is not None else 9999.0, d, dist_km, eta_min))

    # Sort strictly by compatibility (Exact Match first) then closest Haversine distance (km)
    donor_entries.sort(key=lambda item: (0 if item[0] else 1, item[1], item[2].name))

    # Query all Kerala hospitals with positive stock for requested blood_group and sort by closest distance
    hospital_entries = []
    for h in Hospital.query.all():
        stock_map = h.blood_stock_map()
        units = stock_map.get(blood_group, 0)
        if units <= 0:
            continue
        h_lat = h.latitude
        h_lon = h.longitude
        if h_lat is None or h_lon is None:
            h_lat, h_lon = deterministic_district_offset(h.district, h.name)
        dist_km = calculate_distance_km(ref_lat, ref_lon, h_lat, h_lon)
        eta_min = estimate_travel_minutes(dist_km)
        h_dict = h.to_dict()
        h_dict["requested_blood_group"] = blood_group
        h_dict["units_available_for_group"] = units
        h_dict["distance_km"] = dist_km
        h_dict["eta_minutes"] = eta_min
        hospital_entries.append((dist_km if dist_km is not None else 9999.0, -units, h_dict))

    hospital_entries.sort(key=lambda item: (item[0], item[1]))
    return compatible_groups, donor_entries, [item[2] for item in hospital_entries]


@app.route("/api/sos/nearest", methods=["POST"])
def api_sos_nearest():
    """Live proximity lookup returning nearest eligible donors and blood-stock hospitals."""
    data = get_json_payload()
    blood_group = str(data.get("blood_group", "")).strip().upper()
    district = str(data.get("district", "")).strip()
    hospital_name = str(data.get("hospital_name", "")).strip()
    if blood_group not in BLOOD_GROUPS:
        return jsonify({"error": f"blood_group must be one of: {', '.join(BLOOD_GROUPS)}"}), 400
    ref_lat, ref_lon, ref_source = resolve_reference_coords(
        district, hospital_name, data.get("user_latitude"), data.get("user_longitude")
    )
    compatible_groups, donor_entries, nearest_hospitals = rank_nearest_donors_and_hospitals(
        blood_group, district, ref_lat, ref_lon
    )
    donors_payload = []
    for is_exact, _, d, dist_km, eta_min in donor_entries[:12]:
        info = d.to_dict(include_contact=True)
        info["match_type"] = "Exact Match" if is_exact else "Universal Compatible"
        info["distance_km"] = dist_km
        info["eta_minutes"] = eta_min
        donors_payload.append(info)

    return jsonify(
        {
            "reference": {"latitude": ref_lat, "longitude": ref_lon, "source": ref_source},
            "compatible_blood_groups": compatible_groups,
            "nearest_donors": donors_payload,
            "nearest_hospitals": nearest_hospitals[:10],
        }
    )


@app.route("/api/sos", methods=["POST"])
def api_create_sos():
    """Allow emergency patients/families (no login required) or logged-in bikers to broadcast SOS."""
    data = get_json_payload()
    patient_name = str(data.get("patient_name", "")).strip()
    blood_group = str(data.get("blood_group", "")).strip().upper()
    urgency = str(data.get("urgency", "Critical - Immediate")).strip()
    district = str(data.get("district", "")).strip()
    hospital_name = str(data.get("hospital_name", "")).strip()
    default_phone = (
        current_user.phone
        if has_request_context() and current_user and current_user.is_authenticated and current_user.phone
        else ""
    )
    contact_phone = str(data.get("contact_phone", default_phone)).strip()
    biker_network_alerted = bool(data.get("biker_network_alerted", True))

    if not patient_name or not hospital_name or not contact_phone:
        return (
            jsonify(
                {
                    "error": "patient_name, hospital_name, and contact_phone are required"
                }
            ),
            400,
        )
    if blood_group not in BLOOD_GROUPS:
        return (
            jsonify(
                {"error": f"blood_group must be one of: {', '.join(BLOOD_GROUPS)}"}
            ),
            400,
        )
    if urgency not in SOS_URGENCIES:
        return (
            jsonify(
                {"error": f"urgency must be one of: {', '.join(SOS_URGENCIES)}"}
            ),
            400,
        )
    if district not in KERALA_DISTRICTS:
        return (
            jsonify(
                {
                    "error": f"district must be one of: {', '.join(KERALA_DISTRICTS)}"
                }
            ),
            400,
        )

    try:
        units_needed = parse_positive_int(data.get("units_needed", 1), "units_needed")
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    user_lat_raw = data.get("user_latitude")
    user_lon_raw = data.get("user_longitude")
    user_location_label = str(data.get("user_location_label", "")).strip() or district
    ref_lat, ref_lon, ref_source = resolve_reference_coords(
        district, hospital_name, user_lat_raw, user_lon_raw
    )

    response_token = secrets.token_urlsafe(12)
    sos = EmergencySOS(
        patient_name=patient_name,
        blood_group=blood_group,
        units_needed=units_needed,
        urgency=urgency,
        district=district,
        hospital_name=hospital_name,
        contact_phone=contact_phone,
        biker_network_alerted=biker_network_alerted,
        response_token=response_token,
        user_latitude=ref_lat,
        user_longitude=ref_lon,
        user_location_label=user_location_label[:120],
        status="Broadcasted",
    )
    db.session.add(sos)
    db.session.flush()
    sos.tracking_code = f"HNX-SOS-{100 + sos.id}"

    compatible_groups, donor_entries, nearest_hospitals = rank_nearest_donors_and_hospitals(
        blood_group, district, ref_lat, ref_lon
    )
    matching_eligible = [item[2] for item in donor_entries]

    sos_dict = sos.to_dict(include_response_token=True)
    base_url = request.host_url.rstrip("/") if has_request_context() else ""
    accept_url = f"{base_url}/sos/respond/{sos.response_token}"
    sms_text = (
        f"HUMONEXUS SOS {sos.tracking_code}: {units_needed}u {blood_group} needed for {patient_name} "
        f"at {hospital_name}, {district} ({urgency}). Call {contact_phone} or confirm ETA: {accept_url}"
    )
    dispatch_entries = []
    matched_donors_payload = []
    # Send highest-priority Gmail SMTP & SMS alerts to top nearest eligible donors first
    for idx, (is_exact, _, donor, dist_km, eta_min) in enumerate(donor_entries):
        if idx < 10:
            email_status = send_emergency_email(donor.email, donor.name, sos_dict, accept_url=accept_url)
            sms_status = send_emergency_sms(donor.phone, sms_text)
        else:
            email_status = "Queued (Standby Tier)"
            sms_status = "Queued (Standby Tier)"
        donor_info = donor.to_dict(include_contact=True)
        donor_info["match_type"] = "Exact Match" if is_exact else "Universal Compatible"
        donor_info["distance_km"] = dist_km
        donor_info["eta_minutes"] = eta_min
        matched_donors_payload.append(donor_info)
        email_log = DispatchLog(
            sos_id=sos.id,
            donor_name=donor.name,
            channel="Email",
            recipient=donor.email,
            status=email_status,
        )
        sms_log = DispatchLog(
            sos_id=sos.id,
            donor_name=donor.name,
            channel="SMS",
            recipient=donor.phone,
            status=sms_status,
        )
        db.session.add(email_log)
        db.session.add(sms_log)
        dispatch_entries.extend([email_log, sms_log])

    db.session.flush()

    if current_user and current_user.is_authenticated:
        record_audit(
            action="SOS_BROADCAST",
            details=(
                f"{sos.tracking_code} for {patient_name} ({units_needed}u {blood_group}, "
                f"{urgency}) at {hospital_name}, {district} — {len(matching_eligible)} compatible donors alerted"
            ),
            target_type="EmergencySOS",
            target_id=sos.id,
        )
    else:
        db.session.add(
            AuditLog(
                actor_id=None,
                actor_email="emergency-public@humonexus.in",
                actor_role="public_patient",
                action="SOS_BROADCAST",
                target_type="EmergencySOS",
                target_id=sos.id,
                details=(
                    f"Public {sos.tracking_code} for {patient_name} ({units_needed}u {blood_group}, "
                    f"{urgency}) at {hospital_name}, {district} — {len(matching_eligible)} compatible donors alerted"
                )[:500],
            )
        )
    db.session.commit()

    return (
        jsonify(
            {
                "message": "Emergency Blood SOS broadcast created",
                "sos": sos_dict,
                "reference": {"latitude": ref_lat, "longitude": ref_lon, "source": ref_source},
                "accept_url": accept_url,
                "compatible_blood_groups": compatible_groups,
                "matching_eligible_donors_notified": len(matching_eligible),
                "matched_donors": matched_donors_payload,
                "nearest_hospitals": nearest_hospitals[:8],
                "dispatch_logs": [log.to_dict() for log in dispatch_entries],
            }
        ),
        201,
    )


@app.route("/api/sos/track/<tracking_code>", methods=["GET"])
def api_track_sos(tracking_code):
    """Public live SOS status tracker for patient families using Tracking ID (e.g. HNX-SOS-104)."""
    normalized = str(tracking_code or "").strip().upper()
    sos = EmergencySOS.query.filter_by(tracking_code=normalized).first()
    if not sos and normalized.startswith("HNX-SOS-"):
        try:
            sos_id = int(normalized.replace("HNX-SOS-", "", 1)) - 100
            if sos_id > 0:
                sos = db.session.get(EmergencySOS, sos_id)
        except ValueError:
            sos = None
    if not sos:
        return jsonify({"error": f"No SOS found for Tracking ID {normalized}"}), 404

    stages = [
        {"key": "Broadcasted", "label": "Broadcasted", "done": True},
        {
            "key": "Doctor Verified",
            "label": "Doctor Verified",
            "done": sos.status in ("Verified & Dispatched", "Donor En Route", "Fulfilled"),
        },
        {
            "key": "Donor En Route",
            "label": "Donor Accepted",
            "done": sos.status in ("Donor En Route", "Fulfilled") or bool(sos.accepted_at),
        },
        {
            "key": "Fulfilled",
            "label": "Fulfilled",
            "done": sos.status == "Fulfilled",
        },
    ]
    return jsonify({"sos": sos.to_dict(), "stages": stages})


@app.route("/sos/respond/<token>", methods=["GET"])
def sos_donor_respond_page(token):
    """Mobile-friendly One-Tap Donor 'I'm On My Way' confirmation page."""
    sos = EmergencySOS.query.filter_by(response_token=token).first()
    if not sos:
        return (
            "<html><body style='font-family:Inter,sans-serif;padding:24px;text-align:center;'>"
            "<h2>Invalid or Expired SOS Link</h2><p>Please check the main HUMONEXUS portal.</p>"
            "<a href='/'>Return to HUMONEXUS</a></body></html>",
            404,
        )
    code = escape(sos.tracking_code or f"HNX-SOS-{100 + sos.id}")
    blood_group_esc = escape(sos.blood_group)
    patient_name_esc = escape(sos.patient_name)
    hospital_name_esc = escape(sos.hospital_name)
    district_esc = escape(sos.district)
    urgency_esc = escape(sos.urgency)
    status_esc = escape(sos.status)
    accepted_donor_esc = escape(sos.accepted_donor_name or "")
    token_js = json.dumps(token)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <meta name="theme-color" content="#0B192C" />
  <title>Confirm Donation ETA | {code}</title>
  <style>
    body {{ font-family: Inter, -apple-system, sans-serif; background:#F4F8FB; color:#0f172a; margin:0; padding:18px; }}
    .card {{ max-width:480px; margin:20px auto; background:#fff; border-radius:16px; border:1px solid #e2e8f0; box-shadow:0 12px 30px rgba(11,25,44,.12); overflow:hidden; }}
    .hdr {{ background:#0B192C; color:#fff; padding:18px 20px; border-bottom:3px solid #E11D48; }}
    .body {{ padding:20px; }}
    .meta {{ background:#f8fafc; border:1px solid #e2e8f0; border-radius:10px; padding:12px; font-size:14px; line-height:1.6; margin-bottom:14px; }}
    label {{ display:block; font-size:12px; font-weight:700; color:#475569; margin:10px 0 4px; }}
    input {{ width:100%; box-sizing:border-box; padding:10px 12px; font-size:16px; border:1px solid #cbd5e1; border-radius:10px; }}
    .eta-row {{ display:grid; grid-template-columns:repeat(3,1fr); gap:8px; margin:12px 0; }}
    .btn {{ border:none; border-radius:10px; padding:12px; font-size:14px; font-weight:700; cursor:pointer; min-height:44px; }}
    .btn-eta {{ background:#f0fdfa; color:#0d9488; border:1px solid #99f6e4; }}
    .btn-eta.active {{ background:#0d9488; color:#fff; }}
    .btn-main {{ width:100%; background:#E11D48; color:#fff; margin-top:10px; font-size:15px; }}
    .ok {{ background:#ecfdf5; border:1px solid #a7f3d0; color:#065f46; padding:12px; border-radius:10px; margin-top:12px; font-size:14px; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="hdr">
      <div style="font-size:11px;letter-spacing:.7px;color:#5eead4;font-weight:700;">HUMONEXUS ONE-TAP DONOR RESPONSE &bull; {code}</div>
      <h2 style="margin:4px 0 0;font-size:19px;">{blood_group_esc} Blood SOS ({sos.units_needed} Units)</h2>
    </div>
    <div class="body">
      <div class="meta">
        <div><strong>Patient:</strong> {patient_name_esc}</div>
        <div><strong>Hospital:</strong> {hospital_name_esc}, {district_esc}</div>
        <div><strong>Urgency:</strong> {urgency_esc}</div>
        <div><strong>Current Status:</strong> <span id="sosStatusText">{status_esc}</span></div>
      </div>
      <label>Your Name (Optional)</label>
      <input id="donorName" placeholder="e.g. Muhammed Fidhan" value="{accepted_donor_esc}" />
      <label>Select Arrival ETA</label>
      <div class="eta-row">
        <button type="button" class="btn btn-eta active" onclick="pickEta(15, this)">15 mins</button>
        <button type="button" class="btn btn-eta" onclick="pickEta(30, this)">30 mins</button>
        <button type="button" class="btn btn-eta" onclick="pickEta(45, this)">45 mins</button>
      </div>
      <button type="button" class="btn btn-main" onclick="confirmOnMyWay()">Accept &amp; Confirm ETA &mdash; I'm On My Way</button>
      <div id="respMsg" class="ok" style="display:none;"></div>
      <p style="margin-top:14px;font-size:13px;text-align:center;"><a href="/">Open HUMONEXUS Live Grid</a></p>
    </div>
  </div>
  <script>
    let selectedEta = 15;
    function pickEta(mins, el) {{
      selectedEta = mins;
      document.querySelectorAll(".btn-eta").forEach(b => b.classList.remove("active"));
      el.classList.add("active");
    }}
    async function confirmOnMyWay() {{
      const name = document.getElementById("donorName").value.trim();
      const res = await fetch("/api/sos/respond/" + encodeURIComponent({token_js}), {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{ donor_name: name, eta_minutes: selectedEta }})
      }});
      const data = await res.json();
      if (res.ok) {{
        document.getElementById("sosStatusText").textContent = data.sos.status;
        const box = document.getElementById("respMsg");
        box.style.display = "block";
        box.textContent = data.message;
      }} else {{
        alert(data.error || "Unable to confirm response");
      }}
    }}
  </script>
</body>
</html>"""


@app.route("/api/sos/respond/<token>", methods=["POST"])
def api_sos_donor_respond(token):
    """Update SOS status live to 'Donor En Route' when a matched donor confirms ETA."""
    sos = EmergencySOS.query.filter_by(response_token=token).first()
    if not sos:
        return jsonify({"error": "Invalid or expired SOS response token"}), 404

    data = get_json_payload()
    donor_name = str(data.get("donor_name", "")).strip() or "Verified Rapid-Response Donor"
    try:
        eta_minutes = parse_positive_int(data.get("eta_minutes", 15), "eta_minutes")
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    sos.status = "Donor En Route"
    sos.accepted_donor_name = donor_name
    sos.accepted_eta_minutes = eta_minutes
    sos.accepted_at = utc_now()

    code = sos.tracking_code or f"HNX-SOS-{100 + sos.id}"
    db.session.add(
        AuditLog(
            actor_id=None,
            actor_email="donor-response@humonexus.in",
            actor_role="donor",
            action="SOS_DONOR_EN_ROUTE",
            target_type="EmergencySOS",
            target_id=sos.id,
            details=f"{code}: {donor_name} confirmed ETA {eta_minutes} mins — Donor En Route"[:500],
        )
    )
    db.session.commit()

    return jsonify(
        {
            "message": f"Confirmed! {donor_name} is Donor En Route (ETA {eta_minutes} mins) for {code}.",
            "sos": sos.to_dict(),
        }
    )


@app.route("/api/organs", methods=["GET"])
def api_organs_public():
    """Privacy-first organ registry endpoint: returns only transplant hospitals and anonymized counts."""
    transplant_centers = [
        h.to_dict()
        for h in Hospital.query.filter_by(is_organ_transplant_licensed=True)
        .order_by(Hospital.district, Hospital.name)
        .all()
    ]
    pledges = [o.to_public_dict() for o in OrganRegistry.query.order_by(OrganRegistry.id.desc()).all()]
    return jsonify(
        {
            "organ_transplant_centers": transplant_centers,
            "organ_registry": pledges,
            "privacy_policy": "Individual organ donor identities and contacts are strictly protected and routed exclusively to verified K-SOTTO transplant hospitals.",
        }
    )


@app.route("/api/organ-pledge", methods=["POST"])
def api_create_organ_pledge():
    """Public organ donor pledge registration (no login required)."""
    data = get_json_payload()
    is_auth = has_request_context() and current_user and current_user.is_authenticated
    donor_name = str(data.get("donor_name", current_user.name if is_auth else "")).strip()
    blood_group = str(
        data.get("blood_group", (current_user.blood_group or "") if is_auth else "")
    ).strip().upper()
    organ_type = str(data.get("organ_type", "")).strip()
    district = str(data.get("district", current_user.district if is_auth else "")).strip()
    consent_verified = bool(data.get("consent_verified", True))

    if not donor_name:
        return jsonify({"error": "donor_name is required"}), 400
    if blood_group not in BLOOD_GROUPS:
        return (
            jsonify(
                {"error": f"blood_group must be one of: {', '.join(BLOOD_GROUPS)}"}
            ),
            400,
        )
    if organ_type not in ORGAN_TYPES:
        return (
            jsonify(
                {"error": f"organ_type must be one of: {', '.join(ORGAN_TYPES)}"}
            ),
            400,
        )
    if district not in KERALA_DISTRICTS:
        return (
            jsonify(
                {
                    "error": f"district must be one of: {', '.join(KERALA_DISTRICTS)}"
                }
            ),
            400,
        )

    pledge = OrganRegistry(
        donor_name=donor_name,
        blood_group=blood_group,
        organ_type=organ_type,
        district=district,
        consent_verified=consent_verified,
        status="Active Pledge",
    )
    db.session.add(pledge)
    db.session.flush()

    matched_centers = (
        Hospital.query.filter_by(is_organ_transplant_licensed=True, district=district)
        .order_by(Hospital.name)
        .all()
    )
    if not matched_centers:
        matched_centers = (
            Hospital.query.filter_by(is_organ_transplant_licensed=True)
            .order_by(Hospital.district, Hospital.name)
            .limit(3)
            .all()
        )
    routed_hospitals = [
        {
            "id": h.id,
            "name": h.name,
            "district": h.district,
            "contact_number": h.contact_number,
        }
        for h in matched_centers
    ]
    hospital_names = ", ".join(h["name"] for h in routed_hospitals) or "K-SOTTO Central Nodal Desk"

    if is_auth:
        record_audit(
            action="ORGAN_PLEDGE_ROUTED",
            details=f"Organ pledge HNX-ORG-{100 + pledge.id} ({organ_type}, {blood_group}, {district}) routed exclusively to {hospital_names}",
            target_type="OrganRegistry",
            target_id=pledge.id,
        )
    else:
        db.session.add(
            AuditLog(
                actor_id=None,
                actor_email="ksotto-nodal@humonexus.in",
                actor_role="public_donor",
                action="ORGAN_PLEDGE_ROUTED",
                target_type="OrganRegistry",
                target_id=pledge.id,
                details=f"Public organ pledge HNX-ORG-{100 + pledge.id} ({organ_type}, {blood_group}, {district}) routed exclusively to {hospital_names}"[:500],
            )
        )
    db.session.commit()

    return (
        jsonify(
            {
                "message": "Organ donor pledge registered and routed exclusively to verified Kerala transplant hospitals & Doctor/Admin queue.",
                "pledge": pledge.to_public_dict(),
                "routed_hospitals": routed_hospitals,
            }
        ),
        201,
    )


# ---------------------------------------------------------------------------
# Nurse Role Endpoint
# ---------------------------------------------------------------------------


@app.route("/api/nurse/update-resources", methods=["POST"])
@role_required("nurse")
def api_nurse_update_resources():
    data = get_json_payload()
    hospital, error_response = resolve_staff_hospital(data)
    if error_response:
        return error_response

    changes = []
    try:
        if "icu_beds_available" in data and data["icu_beds_available"] is not None:
            hospital.icu_beds_available = parse_non_negative_int(
                data["icu_beds_available"], "icu_beds_available"
            )
            changes.append(f"ICU={hospital.icu_beds_available}")

        if "ventilators_available" in data and data["ventilators_available"] is not None:
            hospital.ventilators_available = parse_non_negative_int(
                data["ventilators_available"], "ventilators_available"
            )
            changes.append(f"Ventilators={hospital.ventilators_available}")

        if "nurses_on_duty" in data and data["nurses_on_duty"] is not None:
            hospital.nurses_on_duty = parse_non_negative_int(
                data["nurses_on_duty"], "nurses_on_duty"
            )
            changes.append(f"Nurses={hospital.nurses_on_duty}")

        # Support blood inventory updates as dict, list, or single blood_group/units_available
        updates_map = {}
        if isinstance(data.get("blood_inventory"), dict):
            updates_map.update(data["blood_inventory"])
        elif isinstance(data.get("blood_inventory"), list):
            for item in data["blood_inventory"]:
                if isinstance(item, dict) and "blood_group" in item:
                    updates_map[item["blood_group"]] = item.get("units_available")

        if "blood_group" in data and "units_available" in data:
            updates_map[data["blood_group"]] = data["units_available"]

        now = utc_now()
        for raw_group, raw_units in updates_map.items():
            group = str(raw_group).strip().upper()
            if group not in BLOOD_GROUPS:
                raise ValueError(f"Invalid blood group: {group}")
            units = parse_non_negative_int(raw_units, f"units for {group}")
            inv = BloodInventory.query.filter_by(
                hospital_id=hospital.id, blood_group=group
            ).first()
            if inv:
                inv.units_available = units
                inv.last_updated = now
            else:
                db.session.add(
                    BloodInventory(
                        hospital_id=hospital.id,
                        blood_group=group,
                        units_available=units,
                        last_updated=now,
                    )
                )
            changes.append(f"{group}={units}u")
    except ValueError as err:
        db.session.rollback()
        return jsonify({"error": str(err)}), 400

    if not changes:
        return jsonify({"error": "No resource fields provided to update"}), 400

    record_audit(
        action="NURSE_RESOURCE_UPDATE",
        details=f"Updated {hospital.name}: {', '.join(changes)}",
        target_type="Hospital",
        target_id=hospital.id,
    )
    record_admin_notification(
        current_user,
        hospital.name,
        f"Updated blood/ICU resources at {hospital.name}: {', '.join(changes)}",
        category="Blood & ICU Resources",
    )
    db.session.commit()

    return jsonify(
        {
            "message": "Hospital blood & ICU resources updated",
            "hospital": hospital.to_dict(),
        }
    )


# ---------------------------------------------------------------------------
# Doctor Role Endpoints
# ---------------------------------------------------------------------------


@app.route("/api/doctor/update-surgery", methods=["POST"])
@role_required("doctor")
def api_doctor_update_surgery():
    data = get_json_payload()
    hospital, error_response = resolve_staff_hospital(data)
    if error_response:
        return error_response

    changes = []
    if "surgeon_status" in data and data["surgeon_status"] is not None:
        status = str(data["surgeon_status"]).strip()
        if status not in SURGEON_STATUSES:
            return (
                jsonify(
                    {
                        "error": f"surgeon_status must be one of: {', '.join(SURGEON_STATUSES)}"
                    }
                ),
                400,
            )
        hospital.surgeon_status = status
        changes.append(f"surgeon_status={status}")

    try:
        if "ot_rooms_ready" in data and data["ot_rooms_ready"] is not None:
            hospital.ot_rooms_ready = parse_non_negative_int(
                data["ot_rooms_ready"], "ot_rooms_ready"
            )
            changes.append(f"ot_rooms_ready={hospital.ot_rooms_ready}")

        if "surgeons_on_duty" in data and data["surgeons_on_duty"] is not None:
            hospital.surgeons_on_duty = parse_non_negative_int(
                data["surgeons_on_duty"], "surgeons_on_duty"
            )
            changes.append(f"surgeons_on_duty={hospital.surgeons_on_duty}")
    except ValueError as err:
        db.session.rollback()
        return jsonify({"error": str(err)}), 400

    if not changes:
        return jsonify({"error": "No surgical status fields provided to update"}), 400

    record_audit(
        action="DOCTOR_SURGERY_UPDATE",
        details=f"Surgical readiness updated for {hospital.name}: {', '.join(changes)}",
        target_type="Hospital",
        target_id=hospital.id,
    )
    record_admin_notification(
        current_user,
        hospital.name,
        f"Updated surgical/OT readiness at {hospital.name}: {', '.join(changes)}",
        category="Surgical & OT Readiness",
    )
    db.session.commit()

    return jsonify(
        {
            "message": "Surgical readiness updated",
            "hospital": hospital.to_dict(),
        }
    )


@app.route("/api/doctor/approve-transfer", methods=["POST"])
@role_required("doctor", "admin")
def api_doctor_approve_transfer():
    """Approve/match an OrganRegistry pledge or authorize a critical trauma/SOS transfer."""
    data = get_json_payload()
    organ_id = data.get("organ_id")
    sos_id = data.get("sos_id")
    notes = str(data.get("notes", "")).strip()

    if organ_id is None and sos_id is None:
        return (
            jsonify(
                {"error": "Provide either organ_id (organ match) or sos_id (trauma transfer)"}
            ),
            400,
        )

    result = {"message": "Approval recorded"}

    if organ_id is not None:
        try:
            organ_id = int(organ_id)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid organ_id"}), 400
        organ = db.session.get(OrganRegistry, organ_id)
        if not organ:
            return jsonify({"error": "Organ registry record not found"}), 404

        requested_status = str(data.get("status", "Matched")).strip()
        if requested_status not in ORGAN_STATUSES:
            return (
                jsonify(
                    {
                        "error": f"status must be one of: {', '.join(ORGAN_STATUSES)}"
                    }
                ),
                400,
            )
        organ.status = requested_status
        organ.consent_verified = True
        result["organ_record"] = organ.to_dict()
        record_audit(
            action="DOCTOR_ORGAN_MATCH_APPROVED",
            details=(
                f"Organ #{organ.id} ({organ.organ_type}, {organ.blood_group}) marked "
                f"'{organ.status}' by {current_user.name}. {notes}".strip()
            ),
            target_type="OrganRegistry",
            target_id=organ.id,
        )
        record_admin_notification(
            current_user,
            current_user.hospital.name if current_user.hospital else organ.district,
            f"Updated Organ Pledge HNX-ORG-{100 + organ.id} ({organ.organ_type}, {organ.blood_group}) -> {organ.status}",
            category="Organ Nodal Readiness",
        )

    if sos_id is not None:
        try:
            sos_id = int(sos_id)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid sos_id"}), 400
        sos = db.session.get(EmergencySOS, sos_id)
        if not sos:
            return jsonify({"error": "Emergency SOS record not found"}), 404

        target_status = str(data.get("sos_status", "Verified & Dispatched")).strip()
        if target_status not in SOS_STATUSES:
            return (
                jsonify(
                    {
                        "error": f"sos_status must be one of: {', '.join(SOS_STATUSES)}"
                    }
                ),
                400,
            )
        sos.status = target_status
        result["sos"] = sos.to_dict()
        record_audit(
            action="DOCTOR_TRAUMA_TRANSFER_APPROVED",
            details=(
                f"Trauma/SOS #{sos.id} for {sos.patient_name} ({sos.blood_group}) "
                f"approved as '{sos.status}' by {current_user.name}. {notes}".strip()
            ),
            target_type="EmergencySOS",
            target_id=sos.id,
        )
        record_admin_notification(
            current_user,
            sos.hospital_name,
            f"Approved SOS {sos.tracking_code or ('#' + str(sos.id))} ({sos.patient_name}, {sos.blood_group}) -> {sos.status}",
            category="Blood SOS Verification",
        )

    db.session.commit()
    return jsonify(result)


# ---------------------------------------------------------------------------
# Admin Role Endpoints
# ---------------------------------------------------------------------------


@app.route("/api/admin/verify-sos/<int:sos_id>", methods=["POST"])
@app.route("/api/sos/<int:sos_id>/verify", methods=["POST"])
@role_required("admin", "doctor")
def api_admin_verify_sos(sos_id):
    sos = db.session.get(EmergencySOS, sos_id)
    if not sos:
        return jsonify({"error": "Emergency SOS request not found"}), 404

    data = get_json_payload()
    new_status = str(data.get("status", "Verified & Dispatched")).strip()
    if new_status not in SOS_STATUSES:
        return (
            jsonify(
                {"error": f"status must be one of: {', '.join(SOS_STATUSES)}"}
            ),
            400,
        )

    alert_bikers = data.get("biker_network_alerted", True)
    sos.status = new_status
    sos.biker_network_alerted = bool(alert_bikers)

    eligible_bikers = [
        d.to_dict(include_contact=True)
        for d in User.query.filter_by(role="patient", district=sos.district).all()
        if d.donor_cooldown_info()[0]
    ]

    actor_label = (
        f"Dr. {current_user.name}"
        if current_user.role == "doctor" and not current_user.name.startswith("Dr.")
        else current_user.name
    )
    verb = "Fulfilled" if new_status == "Fulfilled" else "Verified"
    audit_action = "DOCTOR_VERIFY_SOS" if current_user.role == "doctor" else "ADMIN_VERIFY_SOS"

    record_audit(
        action=audit_action,
        details=(
            f"{verb} by {actor_label} ({current_user.role}): SOS #{sos.id} "
            f"({sos.patient_name}, {sos.blood_group}, {sos.district}) -> {sos.status}; "
            f"biker_alerted={sos.biker_network_alerted}"
        ),
        target_type="EmergencySOS",
        target_id=sos.id,
    )
    if current_user.role == "doctor":
        code = sos.tracking_code or f"HNX-SOS-{100 + sos.id}"
        record_admin_notification(
            current_user,
            sos.hospital_name,
            f"{verb.lower()} SOS {code} ({sos.patient_name}, {sos.blood_group}) -> {sos.status}",
            category="Blood SOS Verification",
        )
    db.session.commit()

    return jsonify(
        {
            "message": f"SOS #{sos.id} {verb.lower()} by {actor_label} ({sos.status})",
            "sos": sos.to_dict(),
            "updated_by": {"name": actor_label, "role": current_user.role},
            "biker_dispatch_candidates": len(eligible_bikers),
        }
    )


@app.route("/api/admin/add-hospital", methods=["POST"])
@role_required("admin")
def api_admin_add_hospital():
    data = get_json_payload()
    name = str(data.get("name", "")).strip()
    district = str(data.get("district", "")).strip()
    address = str(data.get("address", "")).strip()
    contact_number = str(data.get("contact_number", "")).strip()
    surgeon_status = str(data.get("surgeon_status", "Available")).strip()
    is_licensed = bool(data.get("is_organ_transplant_licensed", False))

    if not name or not district or not address or not contact_number:
        return (
            jsonify(
                {
                    "error": "name, district, address, and contact_number are required"
                }
            ),
            400,
        )
    if district not in KERALA_DISTRICTS:
        return (
            jsonify(
                {
                    "error": f"district must be one of: {', '.join(KERALA_DISTRICTS)}"
                }
            ),
            400,
        )
    if surgeon_status not in SURGEON_STATUSES:
        return (
            jsonify(
                {
                    "error": f"surgeon_status must be one of: {', '.join(SURGEON_STATUSES)}"
                }
            ),
            400,
        )

    try:
        icu_beds = parse_non_negative_int(data.get("icu_beds_available", 0), "icu_beds_available")
        ot_rooms = parse_non_negative_int(data.get("ot_rooms_ready", 0), "ot_rooms_ready")
        ventilators = parse_non_negative_int(
            data.get("ventilators_available", 0), "ventilators_available"
        )
        nurses = parse_non_negative_int(data.get("nurses_on_duty", 0), "nurses_on_duty")
        surgeons = parse_non_negative_int(data.get("surgeons_on_duty", 0), "surgeons_on_duty")
        default_blood_units = parse_non_negative_int(
            data.get("default_blood_units", 0), "default_blood_units"
        )
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    lat, lon = deterministic_district_offset(district, name)
    if data.get("latitude") is not None and data.get("longitude") is not None:
        try:
            lat = float(data["latitude"])
            lon = float(data["longitude"])
        except (TypeError, ValueError):
            return jsonify({"error": "latitude and longitude must be valid numbers"}), 400

    hospital = Hospital(
        name=name,
        district=district,
        address=address,
        contact_number=contact_number,
        icu_beds_available=icu_beds,
        ot_rooms_ready=ot_rooms,
        ventilators_available=ventilators,
        nurses_on_duty=nurses,
        surgeons_on_duty=surgeons,
        surgeon_status=surgeon_status,
        is_organ_transplant_licensed=is_licensed,
        latitude=lat,
        longitude=lon,
    )
    db.session.add(hospital)
    db.session.flush()

    initial_stock = data.get("initial_blood_stock", {})
    if not isinstance(initial_stock, dict):
        initial_stock = {}
    now = utc_now()
    for group in BLOOD_GROUPS:
        units = default_blood_units
        if group in initial_stock:
            try:
                units = parse_non_negative_int(initial_stock[group], f"units for {group}")
            except ValueError as err:
                db.session.rollback()
                return jsonify({"error": str(err)}), 400
        db.session.add(
            BloodInventory(
                hospital_id=hospital.id,
                blood_group=group,
                units_available=units,
                last_updated=now,
            )
        )

    record_audit(
        action="ADMIN_ADD_HOSPITAL",
        details=f"Added hospital {hospital.name} ({hospital.district})",
        target_type="Hospital",
        target_id=hospital.id,
    )
    db.session.commit()

    return (
        jsonify(
            {
                "message": "Hospital added to Kerala network",
                "hospital": hospital.to_dict(),
            }
        ),
        201,
    )


@app.route("/api/admin/notifications", methods=["GET"])
@role_required("admin")
def api_admin_notifications():
    """Return real-time Doctor/Nurse update notifications and unread count for Admin."""
    rows = AdminNotification.query.order_by(AdminNotification.id.desc()).limit(50).all()
    unread_count = AdminNotification.query.filter_by(is_read_by_admin=False).count()
    return jsonify(
        {
            "notifications": [n.to_dict() for n in rows],
            "unread_count": unread_count,
        }
    )


@app.route("/api/admin/notifications/read", methods=["POST"])
@role_required("admin")
def api_admin_notifications_mark_read():
    """Mark all (or selected) Admin notifications as read."""
    data = get_json_payload()
    ids = data.get("notification_ids")
    query = AdminNotification.query.filter_by(is_read_by_admin=False)
    if isinstance(ids, list) and ids:
        query = query.filter(AdminNotification.id.in_(ids))
    updated = query.update({"is_read_by_admin": True}, synchronize_session=False)
    db.session.commit()
    return jsonify({"message": f"Marked {updated} notification(s) as read", "unread_count": 0})


@app.route("/api/admin/audit-logs", methods=["GET"])
@role_required("admin")
def api_admin_audit_logs():
    users = User.query.order_by(User.role, User.id).all()
    users_by_role = {role: [] for role in USER_ROLES}
    for u in users:
        users_by_role.setdefault(u.role, []).append(u.to_dict())

    logs = AuditLog.query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(100).all()

    return jsonify(
        {
            "role_counts": {role: len(users_by_role.get(role, [])) for role in USER_ROLES},
            "users_by_role": users_by_role,
            "all_users": [u.to_dict() for u in users],
            "audit_logs": [log.to_dict() for log in logs],
        }
    )


@app.route("/api/admin/dispatch-logs", methods=["GET"])
@role_required("admin")
def api_admin_dispatch_logs():
    """Return recent automated Email & SMS dispatch logs for admin monitoring."""
    logs = DispatchLog.query.order_by(DispatchLog.timestamp.desc(), DispatchLog.id.desc()).limit(150).all()
    return jsonify({"dispatch_logs": [log.to_dict() for log in logs]})


# ---------------------------------------------------------------------------
# Auto-Seeding Realistic Kerala Demo Data
# ---------------------------------------------------------------------------


def get_kerala_hospital_specs():
    """Return realistic hospitals covering all 14 districts of Kerala."""
    return [
        # 1. Thiruvananthapuram
        {
            "name": "Govt. Medical College Thiruvananthapuram",
            "district": "Thiruvananthapuram",
            "address": "Ulloor - Akkulam Rd, Chalakkuzhi, Thiruvananthapuram, Kerala 695011",
            "contact_number": "+91-471-2528300",
            "icu_beds_available": 24,
            "ot_rooms_ready": 8,
            "ventilators_available": 28,
            "nurses_on_duty": 72,
            "surgeons_on_duty": 19,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 26, "A-": 7, "B+": 22, "B-": 5, "O+": 30, "O-": 6, "AB+": 12, "AB-": 4},
        },
        {
            "name": "KIMSHealth Thiruvananthapuram",
            "district": "Thiruvananthapuram",
            "address": "P.B. No. 1, Anayara P.O., Thiruvananthapuram, Kerala 695029",
            "contact_number": "+91-471-2941400",
            "icu_beds_available": 16,
            "ot_rooms_ready": 6,
            "ventilators_available": 20,
            "nurses_on_duty": 54,
            "surgeons_on_duty": 14,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 18, "A-": 5, "B+": 16, "B-": 4, "O+": 22, "O-": 4, "AB+": 9, "AB-": 3},
        },
        # 2. Kollam
        {
            "name": "Govt. Medical College Kollam (Parippally)",
            "district": "Kollam",
            "address": "Parippally, Kollam, Kerala 691574",
            "contact_number": "+91-474-2575050",
            "icu_beds_available": 12,
            "ot_rooms_ready": 4,
            "ventilators_available": 14,
            "nurses_on_duty": 36,
            "surgeons_on_duty": 9,
            "surgeon_status": "On Call",
            "is_organ_transplant_licensed": False,
            "stock": {"A+": 13, "A-": 3, "B+": 12, "B-": 2, "O+": 16, "O-": 2, "AB+": 6, "AB-": 2},
        },
        {
            "name": "NS Memorial Institute of Medical Sciences Kollam",
            "district": "Kollam",
            "address": "Palathara, Thattamala P.O., Kollam, Kerala 691020",
            "contact_number": "+91-474-2723199",
            "icu_beds_available": 11,
            "ot_rooms_ready": 4,
            "ventilators_available": 13,
            "nurses_on_duty": 34,
            "surgeons_on_duty": 8,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 14, "A-": 4, "B+": 11, "B-": 3, "O+": 15, "O-": 3, "AB+": 5, "AB-": 2},
        },
        # 3. Pathanamthitta
        {
            "name": "General Hospital Pathanamthitta",
            "district": "Pathanamthitta",
            "address": "College Rd, Pathanamthitta, Kerala 689645",
            "contact_number": "+91-468-2222464",
            "icu_beds_available": 7,
            "ot_rooms_ready": 2,
            "ventilators_available": 9,
            "nurses_on_duty": 24,
            "surgeons_on_duty": 5,
            "surgeon_status": "On Call",
            "is_organ_transplant_licensed": False,
            "stock": {"A+": 9, "A-": 2, "B+": 8, "B-": 2, "O+": 12, "O-": 2, "AB+": 4, "AB-": 1},
        },
        {
            "name": "Believers Church Medical College Thiruvalla",
            "district": "Pathanamthitta",
            "address": "St. Thomas Nagar, Kuttapuzha, Thiruvalla, Pathanamthitta, Kerala 689103",
            "contact_number": "+91-469-2703100",
            "icu_beds_available": 15,
            "ot_rooms_ready": 5,
            "ventilators_available": 18,
            "nurses_on_duty": 46,
            "surgeons_on_duty": 12,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 15, "A-": 4, "B+": 13, "B-": 3, "O+": 18, "O-": 4, "AB+": 7, "AB-": 2},
        },
        # 4. Alappuzha
        {
            "name": "Govt. T.D. Medical College Alappuzha",
            "district": "Alappuzha",
            "address": "Vandanam, Alappuzha, Kerala 688005",
            "contact_number": "+91-477-2282015",
            "icu_beds_available": 17,
            "ot_rooms_ready": 6,
            "ventilators_available": 21,
            "nurses_on_duty": 49,
            "surgeons_on_duty": 13,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 17, "A-": 4, "B+": 15, "B-": 3, "O+": 20, "O-": 4, "AB+": 8, "AB-": 2},
        },
        {
            "name": "District Hospital Mavelikkara",
            "district": "Alappuzha",
            "address": "Mavelikkara, Alappuzha, Kerala 690101",
            "contact_number": "+91-479-2302255",
            "icu_beds_available": 6,
            "ot_rooms_ready": 2,
            "ventilators_available": 7,
            "nurses_on_duty": 20,
            "surgeons_on_duty": 4,
            "surgeon_status": "On Call",
            "is_organ_transplant_licensed": False,
            "stock": {"A+": 8, "A-": 2, "B+": 7, "B-": 1, "O+": 10, "O-": 2, "AB+": 3, "AB-": 1},
        },
        # 5. Kottayam
        {
            "name": "Govt. Medical College Kottayam (MCH Kottayam)",
            "district": "Kottayam",
            "address": "Gandhi Nagar, Arpookara, Kottayam, Kerala 686008",
            "contact_number": "+91-481-2597284",
            "icu_beds_available": 20,
            "ot_rooms_ready": 7,
            "ventilators_available": 24,
            "nurses_on_duty": 58,
            "surgeons_on_duty": 16,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 21, "A-": 6, "B+": 18, "B-": 4, "O+": 24, "O-": 5, "AB+": 10, "AB-": 3},
        },
        {
            "name": "Caritas Hospital Kottayam",
            "district": "Kottayam",
            "address": "Thellakom P.O., Kottayam, Kerala 686630",
            "contact_number": "+91-481-2790025",
            "icu_beds_available": 14,
            "ot_rooms_ready": 5,
            "ventilators_available": 16,
            "nurses_on_duty": 41,
            "surgeons_on_duty": 11,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 15, "A-": 4, "B+": 13, "B-": 3, "O+": 17, "O-": 3, "AB+": 7, "AB-": 2},
        },
        # 6. Idukki
        {
            "name": "Govt. Medical College Idukki (Painavu)",
            "district": "Idukki",
            "address": "Cheruthoni - Painavu Rd, Idukki, Kerala 685602",
            "contact_number": "+91-4862-233075",
            "icu_beds_available": 8,
            "ot_rooms_ready": 3,
            "ventilators_available": 10,
            "nurses_on_duty": 26,
            "surgeons_on_duty": 6,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": False,
            "stock": {"A+": 10, "A-": 2, "B+": 9, "B-": 2, "O+": 13, "O-": 2, "AB+": 4, "AB-": 1},
        },
        {
            "name": "St. John's Hospital Kattappana",
            "district": "Idukki",
            "address": "Kattappana, Idukki, Kerala 685508",
            "contact_number": "+91-4868-272230",
            "icu_beds_available": 7,
            "ot_rooms_ready": 2,
            "ventilators_available": 8,
            "nurses_on_duty": 22,
            "surgeons_on_duty": 5,
            "surgeon_status": "On Call",
            "is_organ_transplant_licensed": False,
            "stock": {"A+": 9, "A-": 2, "B+": 8, "B-": 1, "O+": 11, "O-": 2, "AB+": 4, "AB-": 1},
        },
        # 7. Ernakulam
        {
            "name": "Amrita Institute Kochi",
            "district": "Ernakulam",
            "address": "Ponekkara, AIMS P.O., Kochi, Ernakulam, Kerala 682041",
            "contact_number": "+91-484-2851234",
            "icu_beds_available": 22,
            "ot_rooms_ready": 9,
            "ventilators_available": 26,
            "nurses_on_duty": 64,
            "surgeons_on_duty": 18,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 24, "A-": 7, "B+": 21, "B-": 5, "O+": 28, "O-": 6, "AB+": 11, "AB-": 4},
        },
        {
            "name": "Govt. Medical College Ernakulam (Kalamassery)",
            "district": "Ernakulam",
            "address": "HMT Colony P.O., Kalamassery, Ernakulam, Kerala 683503",
            "contact_number": "+91-484-2411460",
            "icu_beds_available": 16,
            "ot_rooms_ready": 5,
            "ventilators_available": 19,
            "nurses_on_duty": 45,
            "surgeons_on_duty": 12,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 17, "A-": 4, "B+": 15, "B-": 3, "O+": 21, "O-": 4, "AB+": 8, "AB-": 2},
        },
        {
            "name": "Aster Medcity Kochi",
            "district": "Ernakulam",
            "address": "Kuttisahib Rd, Cheranelloor, South Chittoor, Kochi, Kerala 682027",
            "contact_number": "+91-484-6699999",
            "icu_beds_available": 19,
            "ot_rooms_ready": 7,
            "ventilators_available": 22,
            "nurses_on_duty": 56,
            "surgeons_on_duty": 15,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 19, "A-": 5, "B+": 17, "B-": 4, "O+": 23, "O-": 5, "AB+": 9, "AB-": 3},
        },
        # 8. Thrissur
        {
            "name": "Govt. Medical College Thrissur (MCH Thrissur)",
            "district": "Thrissur",
            "address": "Mulagunnathukavu, Thrissur, Kerala 680596",
            "contact_number": "+91-487-2200310",
            "icu_beds_available": 18,
            "ot_rooms_ready": 6,
            "ventilators_available": 22,
            "nurses_on_duty": 52,
            "surgeons_on_duty": 14,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 20, "A-": 5, "B+": 17, "B-": 4, "O+": 23, "O-": 4, "AB+": 9, "AB-": 3},
        },
        {
            "name": "Jubilee Mission Medical College Thrissur",
            "district": "Thrissur",
            "address": "Bishop Alapatt Rd, East Fort, Thrissur, Kerala 680005",
            "contact_number": "+91-487-2432200",
            "icu_beds_available": 14,
            "ot_rooms_ready": 5,
            "ventilators_available": 17,
            "nurses_on_duty": 43,
            "surgeons_on_duty": 11,
            "surgeon_status": "On Call",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 15, "A-": 4, "B+": 14, "B-": 3, "O+": 18, "O-": 3, "AB+": 7, "AB-": 2},
        },
        # 9. Palakkad
        {
            "name": "District Hospital Palakkad",
            "district": "Palakkad",
            "address": "Robinson Rd, Santhi Nagar, Palakkad, Kerala 678001",
            "contact_number": "+91-491-2533327",
            "icu_beds_available": 10,
            "ot_rooms_ready": 3,
            "ventilators_available": 12,
            "nurses_on_duty": 31,
            "surgeons_on_duty": 7,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": False,
            "stock": {"A+": 12, "A-": 3, "B+": 11, "B-": 2, "O+": 15, "O-": 3, "AB+": 5, "AB-": 2},
        },
        {
            "name": "PK Das Institute of Medical Sciences Ottapalam",
            "district": "Palakkad",
            "address": "Vaniamkulam, Ottapalam, Palakkad, Kerala 679522",
            "contact_number": "+91-466-2344500",
            "icu_beds_available": 11,
            "ot_rooms_ready": 4,
            "ventilators_available": 13,
            "nurses_on_duty": 33,
            "surgeons_on_duty": 8,
            "surgeon_status": "On Call",
            "is_organ_transplant_licensed": False,
            "stock": {"A+": 13, "A-": 3, "B+": 10, "B-": 2, "O+": 14, "O-": 2, "AB+": 5, "AB-": 1},
        },
        # 10. Malappuram
        {
            "name": "Govt. Medical College Manjeri",
            "district": "Malappuram",
            "address": "Medical College Rd, Manjeri, Malappuram, Kerala 676121",
            "contact_number": "+91-483-2764056",
            "icu_beds_available": 12,
            "ot_rooms_ready": 4,
            "ventilators_available": 14,
            "nurses_on_duty": 36,
            "surgeons_on_duty": 8,
            "surgeon_status": "In Surgery",
            "is_organ_transplant_licensed": False,
            "stock": {"A+": 13, "A-": 3, "B+": 11, "B-": 2, "O+": 16, "O-": 2, "AB+": 5, "AB-": 2},
        },
        {
            "name": "KIMS Alshifa Perinthalmanna",
            "district": "Malappuram",
            "address": "Ooty Road, Perinthalmanna, Malappuram, Kerala 679322",
            "contact_number": "+91-4933-227616",
            "icu_beds_available": 11,
            "ot_rooms_ready": 4,
            "ventilators_available": 13,
            "nurses_on_duty": 34,
            "surgeons_on_duty": 9,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 14, "A-": 4, "B+": 12, "B-": 3, "O+": 17, "O-": 3, "AB+": 6, "AB-": 2},
        },
        # 11. Kozhikode
        {
            "name": "Govt. Medical College Kozhikode (MCH Kozhikode)",
            "district": "Kozhikode",
            "address": "Medical College P.O., Kozhikode, Kerala 673008",
            "contact_number": "+91-495-2350216",
            "icu_beds_available": 25,
            "ot_rooms_ready": 8,
            "ventilators_available": 30,
            "nurses_on_duty": 74,
            "surgeons_on_duty": 20,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 25, "A-": 7, "B+": 22, "B-": 5, "O+": 29, "O-": 6, "AB+": 11, "AB-": 4},
        },
        {
            "name": "Aster MIMS Kozhikode",
            "district": "Kozhikode",
            "address": "Mini Bypass Rd, Govindapuram, Kozhikode, Kerala 673016",
            "contact_number": "+91-495-2488000",
            "icu_beds_available": 14,
            "ot_rooms_ready": 5,
            "ventilators_available": 18,
            "nurses_on_duty": 42,
            "surgeons_on_duty": 11,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 16, "A-": 4, "B+": 14, "B-": 3, "O+": 19, "O-": 2, "AB+": 8, "AB-": 1},
        },
        {
            "name": "Baby Memorial Hospital Kozhikode",
            "district": "Kozhikode",
            "address": "Indira Gandhi Rd, Arayidathupalam, Kozhikode, Kerala 673004",
            "contact_number": "+91-495-2723272",
            "icu_beds_available": 12,
            "ot_rooms_ready": 6,
            "ventilators_available": 15,
            "nurses_on_duty": 38,
            "surgeons_on_duty": 10,
            "surgeon_status": "On Call",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 14, "A-": 5, "B+": 12, "B-": 4, "O+": 17, "O-": 3, "AB+": 7, "AB-": 2},
        },
        # 12. Wayanad
        {
            "name": "Govt. Medical College Wayanad (Mananthavady)",
            "district": "Wayanad",
            "address": "Mananthavady, Wayanad, Kerala 670645",
            "contact_number": "+91-4935-240264",
            "icu_beds_available": 9,
            "ot_rooms_ready": 3,
            "ventilators_available": 11,
            "nurses_on_duty": 27,
            "surgeons_on_duty": 6,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": False,
            "stock": {"A+": 11, "A-": 2, "B+": 10, "B-": 2, "O+": 14, "O-": 2, "AB+": 4, "AB-": 1},
        },
        {
            "name": "DM WIMS Medical College Meppadi",
            "district": "Wayanad",
            "address": "Naseera Nagar, Meppadi, Wayanad, Kerala 673577",
            "contact_number": "+91-4936-287000",
            "icu_beds_available": 10,
            "ot_rooms_ready": 4,
            "ventilators_available": 12,
            "nurses_on_duty": 30,
            "surgeons_on_duty": 7,
            "surgeon_status": "On Call",
            "is_organ_transplant_licensed": False,
            "stock": {"A+": 12, "A-": 3, "B+": 10, "B-": 2, "O+": 13, "O-": 2, "AB+": 5, "AB-": 1},
        },
        # 13. Kannur
        {
            "name": "Govt. Medical College Kannur (MCH Pariyaram)",
            "district": "Kannur",
            "address": "Pariyaram, Kannur, Kerala 670503",
            "contact_number": "+91-497-2808111",
            "icu_beds_available": 19,
            "ot_rooms_ready": 6,
            "ventilators_available": 22,
            "nurses_on_duty": 54,
            "surgeons_on_duty": 14,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 18, "A-": 5, "B+": 16, "B-": 4, "O+": 22, "O-": 4, "AB+": 8, "AB-": 3},
        },
        {
            "name": "Aster MIMS Kannur",
            "district": "Kannur",
            "address": "Chala East, NH 66, Kannur, Kerala 670621",
            "contact_number": "+91-497-2736000",
            "icu_beds_available": 12,
            "ot_rooms_ready": 4,
            "ventilators_available": 14,
            "nurses_on_duty": 36,
            "surgeons_on_duty": 9,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": True,
            "stock": {"A+": 14, "A-": 4, "B+": 12, "B-": 3, "O+": 16, "O-": 3, "AB+": 6, "AB-": 2},
        },
        # 14. Kasaragod
        {
            "name": "General Hospital Kasaragod",
            "district": "Kasaragod",
            "address": "Taluk Rd, Kasaragod, Kerala 671121",
            "contact_number": "+91-4994-230080",
            "icu_beds_available": 7,
            "ot_rooms_ready": 2,
            "ventilators_available": 8,
            "nurses_on_duty": 22,
            "surgeons_on_duty": 5,
            "surgeon_status": "On Call",
            "is_organ_transplant_licensed": False,
            "stock": {"A+": 9, "A-": 2, "B+": 8, "B-": 2, "O+": 12, "O-": 2, "AB+": 4, "AB-": 1},
        },
        {
            "name": "KIMS Sunrise Hospital Kanhangad",
            "district": "Kasaragod",
            "address": "Kanhangad, Kasaragod, Kerala 671315",
            "contact_number": "+91-467-2204000",
            "icu_beds_available": 8,
            "ot_rooms_ready": 3,
            "ventilators_available": 9,
            "nurses_on_duty": 25,
            "surgeons_on_duty": 6,
            "surgeon_status": "Available",
            "is_organ_transplant_licensed": False,
            "stock": {"A+": 10, "A-": 2, "B+": 9, "B-": 2, "O+": 13, "O-": 2, "AB+": 4, "AB-": 1},
        },
    ]


def get_kerala_donor_specs(today, default_hospital_id=None):
    """Return 32+ Kerala blood donors across all 8 blood groups and all 14 districts."""
    return [
        {
            "name": "Viva Rapid-Response Donor",
            "email": os.environ.get("DEMO_DONOR_EMAIL", "").strip().lower() or "donor.kerala@humonexus.in",
            "phone": os.environ.get("DEMO_DONOR_PHONE", "").strip() or "+91 98470 11223",
            "password": "user123",
            "role": "patient",
            "blood_group": "O+",
            "district": "Malappuram",
            "hospital_id": None,
            "last_donation_date": None,
            "availability_window": "24/7 Viva Rapid Response",
            "is_available_now": True,
        },
        {
            "name": "Muhammed Fidhan",
            "email": "fidhan.kvm@gmail.com",
            "phone": "+91-7356623259",
            "password": "user123",
            "role": "patient",
            "blood_group": "O-",
            "district": "Malappuram",
            "hospital_id": None,
            "last_donation_date": None,
            "availability_window": "24/7 Emergency",
            "is_available_now": True,
        },
        {
            "name": "Muhammed Nashid (Biker Lead)",
            "email": "nashid.biker@humonexus.in",
            "phone": "+91-9847000404",
            "password": "user123",
            "role": "patient",
            "blood_group": "O-",
            "district": "Malappuram",
            "hospital_id": default_hospital_id,
            "last_donation_date": today - timedelta(days=135),
            "availability_window": "24/7 Emergency",
            "is_available_now": True,
        },
        {
            "name": "Muhammed Jaseel",
            "email": "jaseel.biker@humonexus.in",
            "phone": "+91-9895112201",
            "password": "user123",
            "role": "patient",
            "blood_group": "B+",
            "district": "Kozhikode",
            "hospital_id": None,
            "last_donation_date": today - timedelta(days=180),
            "availability_window": "6 PM - 9 AM",
            "is_available_now": True,
        },
        {
            "name": "Vivek Narayanan",
            "email": "vivek.n@humonexus.in",
            "phone": "+91-9446334403",
            "password": "user123",
            "role": "patient",
            "blood_group": "AB+",
            "district": "Thrissur",
            "hospital_id": None,
            "last_donation_date": today - timedelta(days=102),
            "availability_window": "Weekends & Nights",
            "is_available_now": True,
        },
        {
            "name": "Sreya Suresh (Cooldown)",
            "email": "sreya.suresh@humonexus.in",
            "phone": "+91-9745445504",
            "password": "user123",
            "role": "patient",
            "blood_group": "O+",
            "district": "Thiruvananthapuram",
            "hospital_id": None,
            "last_donation_date": today - timedelta(days=18),
            "availability_window": "6 PM - 9 AM",
            "is_available_now": False,
        },
        {
            "name": "Salman Faris (Cooldown)",
            "email": "salman.f@humonexus.in",
            "phone": "+91-9633556605",
            "password": "user123",
            "role": "patient",
            "blood_group": "A-",
            "district": "Malappuram",
            "hospital_id": None,
            "last_donation_date": today - timedelta(days=54),
            "availability_window": "Weekends & Nights",
            "is_available_now": False,
        },
        # Expanded 26 additional donors across all 14 districts & 8 blood groups
        {"name": "Arjun Menon", "email": "arjun.tvm@humonexus.in", "phone": "+91-9447110001", "password": "user123", "role": "patient", "blood_group": "O-", "district": "Thiruvananthapuram", "hospital_id": None, "last_donation_date": today - timedelta(days=145), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Meera Krishnan", "email": "meera.tvm@humonexus.in", "phone": "+91-9447110002", "password": "user123", "role": "patient", "blood_group": "A-", "district": "Thiruvananthapuram", "hospital_id": None, "last_donation_date": today - timedelta(days=120), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Nikhil Varghese", "email": "nikhil.klm@humonexus.in", "phone": "+91-9447110003", "password": "user123", "role": "patient", "blood_group": "B-", "district": "Kollam", "hospital_id": None, "last_donation_date": today - timedelta(days=160), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Athira Chandran", "email": "athira.klm@humonexus.in", "phone": "+91-9447110004", "password": "user123", "role": "patient", "blood_group": "O+", "district": "Kollam", "hospital_id": None, "last_donation_date": today - timedelta(days=32), "availability_window": "Weekends & Nights", "is_available_now": False},
        {"name": "Jithin Thomas", "email": "jithin.pta@humonexus.in", "phone": "+91-9447110005", "password": "user123", "role": "patient", "blood_group": "AB-", "district": "Pathanamthitta", "hospital_id": None, "last_donation_date": today - timedelta(days=115), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Sneha Mathews", "email": "sneha.pta@humonexus.in", "phone": "+91-9447110006", "password": "user123", "role": "patient", "blood_group": "A+", "district": "Pathanamthitta", "hospital_id": None, "last_donation_date": today - timedelta(days=98), "availability_window": "6 PM - 9 AM", "is_available_now": True},
        {"name": "Harikrishnan S", "email": "hari.alp@humonexus.in", "phone": "+91-9447110007", "password": "user123", "role": "patient", "blood_group": "B+", "district": "Alappuzha", "hospital_id": None, "last_donation_date": today - timedelta(days=130), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Anjali Das", "email": "anjali.alp@humonexus.in", "phone": "+91-9447110008", "password": "user123", "role": "patient", "blood_group": "O-", "district": "Alappuzha", "hospital_id": None, "last_donation_date": today - timedelta(days=200), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Basil George", "email": "basil.ktm@humonexus.in", "phone": "+91-9447110009", "password": "user123", "role": "patient", "blood_group": "AB+", "district": "Kottayam", "hospital_id": None, "last_donation_date": today - timedelta(days=150), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Divya Kurian", "email": "divya.ktm@humonexus.in", "phone": "+91-9447110010", "password": "user123", "role": "patient", "blood_group": "A-", "district": "Kottayam", "hospital_id": None, "last_donation_date": today - timedelta(days=41), "availability_window": "6 PM - 9 AM", "is_available_now": False},
        {"name": "Roshan Sebastian", "email": "roshan.idk@humonexus.in", "phone": "+91-9447110011", "password": "user123", "role": "patient", "blood_group": "O+", "district": "Idukki", "hospital_id": None, "last_donation_date": today - timedelta(days=110), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Neha Antony", "email": "neha.idk@humonexus.in", "phone": "+91-9447110012", "password": "user123", "role": "patient", "blood_group": "B-", "district": "Idukki", "hospital_id": None, "last_donation_date": today - timedelta(days=190), "availability_window": "Weekends & Nights", "is_available_now": True},
        {"name": "Fawas Ibrahim", "email": "fawas.ekm@humonexus.in", "phone": "+91-9447110013", "password": "user123", "role": "patient", "blood_group": "O-", "district": "Ernakulam", "hospital_id": None, "last_donation_date": today - timedelta(days=140), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Lakshmi Priya", "email": "lakshmi.ekm@humonexus.in", "phone": "+91-9447110014", "password": "user123", "role": "patient", "blood_group": "AB-", "district": "Ernakulam", "hospital_id": None, "last_donation_date": today - timedelta(days=175), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Sooraj Pillai", "email": "sooraj.ekm@humonexus.in", "phone": "+91-9447110015", "password": "user123", "role": "patient", "blood_group": "B+", "district": "Ernakulam", "hospital_id": None, "last_donation_date": today - timedelta(days=12), "availability_window": "6 PM - 9 AM", "is_available_now": False},
        {"name": "Midhun Mohan", "email": "midhun.tsr@humonexus.in", "phone": "+91-9447110016", "password": "user123", "role": "patient", "blood_group": "A-", "district": "Thrissur", "hospital_id": None, "last_donation_date": today - timedelta(days=125), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Gopika Warrier", "email": "gopika.tsr@humonexus.in", "phone": "+91-9447110017", "password": "user123", "role": "patient", "blood_group": "O+", "district": "Thrissur", "hospital_id": None, "last_donation_date": today - timedelta(days=210), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Karthik Subramanian", "email": "karthik.pkd@humonexus.in", "phone": "+91-9447110018", "password": "user123", "role": "patient", "blood_group": "B-", "district": "Palakkad", "hospital_id": None, "last_donation_date": today - timedelta(days=132), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Reshma Unnikrishnan", "email": "reshma.pkd@humonexus.in", "phone": "+91-9447110019", "password": "user123", "role": "patient", "blood_group": "A+", "district": "Palakkad", "hospital_id": None, "last_donation_date": today - timedelta(days=64), "availability_window": "Weekends & Nights", "is_available_now": False},
        {"name": "Shibil Rahman", "email": "shibil.mlp@humonexus.in", "phone": "+91-9447110020", "password": "user123", "role": "patient", "blood_group": "AB-", "district": "Malappuram", "hospital_id": None, "last_donation_date": today - timedelta(days=148), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Safna K", "email": "safna.mlp@humonexus.in", "phone": "+91-9447110021", "password": "user123", "role": "patient", "blood_group": "B+", "district": "Malappuram", "hospital_id": None, "last_donation_date": today - timedelta(days=105), "availability_window": "6 PM - 9 AM", "is_available_now": True},
        {"name": "Niyas Aboobacker", "email": "niyas.kkd@humonexus.in", "phone": "+91-9447110022", "password": "user123", "role": "patient", "blood_group": "O-", "district": "Kozhikode", "hospital_id": None, "last_donation_date": today - timedelta(days=165), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Devika Raj", "email": "devika.kkd@humonexus.in", "phone": "+91-9447110023", "password": "user123", "role": "patient", "blood_group": "AB+", "district": "Kozhikode", "hospital_id": None, "last_donation_date": today - timedelta(days=27), "availability_window": "Weekends & Nights", "is_available_now": False},
        {"name": "Amal Jose", "email": "amal.wyd@humonexus.in", "phone": "+91-9447110024", "password": "user123", "role": "patient", "blood_group": "A+", "district": "Wayanad", "hospital_id": None, "last_donation_date": today - timedelta(days=122), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Fathima Zoya", "email": "zoya.wyd@humonexus.in", "phone": "+91-9447110025", "password": "user123", "role": "patient", "blood_group": "O+", "district": "Wayanad", "hospital_id": None, "last_donation_date": today - timedelta(days=155), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "VishnuPrasad K", "email": "vishnu.knr@humonexus.in", "phone": "+91-9447110026", "password": "user123", "role": "patient", "blood_group": "B-", "district": "Kannur", "hospital_id": None, "last_donation_date": today - timedelta(days=118), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Rifaath Nazer", "email": "rifaath.knr@humonexus.in", "phone": "+91-9447110027", "password": "user123", "role": "patient", "blood_group": "A-", "district": "Kannur", "hospital_id": None, "last_donation_date": today - timedelta(days=71), "availability_window": "6 PM - 9 AM", "is_available_now": False},
        {"name": "Pranav Shetty", "email": "pranav.ksd@humonexus.in", "phone": "+91-9447110028", "password": "user123", "role": "patient", "blood_group": "O-", "district": "Kasaragod", "hospital_id": None, "last_donation_date": today - timedelta(days=142), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Amina Beevi", "email": "amina.ksd@humonexus.in", "phone": "+91-9447110029", "password": "user123", "role": "patient", "blood_group": "AB+", "district": "Kasaragod", "hospital_id": None, "last_donation_date": today - timedelta(days=195), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Rahul Ravindran", "email": "rahul.tvm@humonexus.in", "phone": "+91-9447110030", "password": "user123", "role": "patient", "blood_group": "B+", "district": "Thiruvananthapuram", "hospital_id": None, "last_donation_date": today - timedelta(days=112), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Sana Sulfikar", "email": "sana.ekm@humonexus.in", "phone": "+91-9447110031", "password": "user123", "role": "patient", "blood_group": "A+", "district": "Ernakulam", "hospital_id": None, "last_donation_date": today - timedelta(days=134), "availability_window": "24/7 Emergency", "is_available_now": True},
        {"name": "Dileep Kumar", "email": "dileep.pkd@humonexus.in", "phone": "+91-9447110032", "password": "user123", "role": "patient", "blood_group": "O+", "district": "Palakkad", "hospital_id": None, "last_donation_date": today - timedelta(days=167), "availability_window": "24/7 Emergency", "is_available_now": True},
    ]


def seed_database():
    """Populate realistic Kerala hospitals across 14 districts, 32+ donors, staff accounts, SOS alerts, and organ pledges."""
    if Hospital.query.count() > 0 or User.query.count() > 0:
        return

    now = utc_now()
    today = date.today()

    hospital_specs = get_kerala_hospital_specs()
    hospitals = []
    for spec in hospital_specs:
        stock = spec.pop("stock")
        if "latitude" not in spec or spec.get("latitude") is None:
            lat, lon = deterministic_district_offset(spec["district"], spec["name"])
            spec["latitude"] = lat
            spec["longitude"] = lon
        hosp = Hospital(**spec)
        db.session.add(hosp)
        db.session.flush()
        hospitals.append(hosp)
        for group in BLOOD_GROUPS:
            db.session.add(
                BloodInventory(
                    hospital_id=hosp.id,
                    blood_group=group,
                    units_available=stock.get(group, 0),
                    last_updated=now,
                )
            )

    aster_mims = next((h for h in hospitals if h.name == "Aster MIMS Kozhikode"), hospitals[0])
    kims_alshifa = next((h for h in hospitals if h.name == "KIMS Alshifa Perinthalmanna"), hospitals[0])

    staff_specs = [
        {
            "name": "Shaham",
            "email": "shaham007@gmail.com",
            "phone": "+91-9447000101",
            "password": "shan123",
            "role": "admin",
            "blood_group": "O+",
            "district": "Malappuram",
            "hospital_id": None,
            "last_donation_date": None,
        },
        {
            "name": " DR Isha",
            "email": "isha007@gmail.com",
            "phone": "+91-9447000202",
            "password": "isha123",
            "role": "doctor",
            "blood_group": "A+",
            "district": "Kozhikode",
            "hospital_id": aster_mims.id,
            "last_donation_date": None,
        },
        {
            "name": "Naja Jasmin",
            "email": "najajinu@gmail.com",
            "phone": "+91-9447000303",
            "password": "naja123",
            "role": "nurse",
            "blood_group": "B+",
            "district": "Kozhikode",
            "hospital_id": aster_mims.id,
            "last_donation_date": None,
        },
    ]

    user_specs = staff_specs + get_kerala_donor_specs(today, default_hospital_id=kims_alshifa.id)
    for spec in user_specs:
        raw_pw = spec.pop("password")
        if "latitude" not in spec or spec.get("latitude") is None:
            lat, lon = deterministic_district_offset(spec["district"], spec["email"])
            spec["latitude"] = lat
            spec["longitude"] = lon
        u = User(**spec)
        u.set_password(raw_pw)
        db.session.add(u)

    sos_seeds = [
        EmergencySOS(
            tracking_code="HNX-SOS-101",
            response_token=secrets.token_urlsafe(12),
            patient_name="Shahana",
            blood_group="O-",
            units_needed=3,
            urgency="Critical — Within 1 Hour",
            district="Malappuram",
            hospital_name="Govt. Medical College Manjeri",
            contact_phone="+91-9847011223",
            biker_network_alerted=True,
            status="Broadcasted",
            created_at=now - timedelta(minutes=12),
        ),
        EmergencySOS(
            tracking_code="HNX-SOS-102",
            response_token=secrets.token_urlsafe(12),
            patient_name="Nidhin",
            blood_group="AB-",
            units_needed=2,
            urgency="Urgent — Within 3 Hours",
            district="Kozhikode",
            hospital_name="Aster MIMS Kozhikode",
            contact_phone="+91-9447122334",
            biker_network_alerted=True,
            status="Verified & Dispatched",
            created_at=now - timedelta(minutes=34),
        ),
        EmergencySOS(
            tracking_code="HNX-SOS-103",
            response_token=secrets.token_urlsafe(12),
            patient_name="Nandhana",
            blood_group="B+",
            units_needed=4,
            urgency="Critical — Within 1 Hour",
            district="Ernakulam",
            hospital_name="Amrita Institute Kochi",
            contact_phone="+91-9895033445",
            biker_network_alerted=True,
            status="Donor En Route",
            accepted_donor_name="Fawas Ibrahim",
            accepted_eta_minutes=15,
            accepted_at=now - timedelta(minutes=2),
            created_at=now - timedelta(minutes=8),
        ),
    ]
    db.session.add_all(sos_seeds)

    organ_seeds = [
        OrganRegistry(
            donor_name="Ramesh Nair",
            blood_group="O+",
            organ_type="Kidney",
            district="Kozhikode",
            consent_verified=True,
            status="Active Pledge",
        ),
        OrganRegistry(
            donor_name="Haniya",
            blood_group="A+",
            organ_type="Cornea",
            district="Malappuram",
            consent_verified=True,
            status="Active Pledge",
        ),
        OrganRegistry(
            donor_name="Joseph",
            blood_group="B+",
            organ_type="Liver",
            district="Ernakulam",
            consent_verified=True,
            status="Matched",
        ),
        OrganRegistry(
            donor_name="Kavya Pillai",
            blood_group="O-",
            organ_type="Heart",
            district="Thiruvananthapuram",
            consent_verified=True,
            status="Active Pledge",
        ),
    ]
    db.session.add_all(organ_seeds)

    record_audit(
        action="SYSTEM_AUTO_SEED",
        details="Initialized HUMONEXUS Kerala 14-district network with hospitals, 32+ donors, active SOS alerts, and privacy-first organ pledges.",
        target_type="System",
    )
    db.session.commit()


def ensure_expanded_kerala_seed():
    """Idempotently add missing 14-district hospitals & 30+ donors to an existing database without touching custom records."""
    now = utc_now()
    today = date.today()
    existing_hospital_names = {h.name for h in Hospital.query.all()}
    added_hospitals = 0
    for spec in get_kerala_hospital_specs():
        if spec["name"] in existing_hospital_names:
            continue
        stock = spec.pop("stock")
        if "latitude" not in spec or spec.get("latitude") is None:
            lat, lon = deterministic_district_offset(spec["district"], spec["name"])
            spec["latitude"] = lat
            spec["longitude"] = lon
        hosp = Hospital(**spec)
        db.session.add(hosp)
        db.session.flush()
        for group in BLOOD_GROUPS:
            db.session.add(
                BloodInventory(
                    hospital_id=hosp.id,
                    blood_group=group,
                    units_available=stock.get(group, 0),
                    last_updated=now,
                )
            )
        added_hospitals += 1

    existing_emails = {u.email.lower() for u in User.query.all()}
    added_donors = 0
    for spec in get_kerala_donor_specs(today):
        if spec["email"].lower() in existing_emails:
            continue
        raw_pw = spec.pop("password")
        if "latitude" not in spec or spec.get("latitude") is None:
            lat, lon = deterministic_district_offset(spec["district"], spec["email"])
            spec["latitude"] = lat
            spec["longitude"] = lon
        u = User(**spec)
        u.set_password(raw_pw)
        db.session.add(u)
        existing_emails.add(spec["email"].lower())
        added_donors += 1

    # Backfill coordinates on any existing hospitals & users missing lat/lon
    for h in Hospital.query.all():
        if h.latitude is None or h.longitude is None:
            h.latitude, h.longitude = deterministic_district_offset(h.district, h.name)
    for u in User.query.all():
        if u.latitude is None or u.longitude is None:
            u.latitude, u.longitude = deterministic_district_offset(u.district, u.email)

    # Backfill tracking_code & response_token on any legacy SOS rows
    for sos in EmergencySOS.query.all():
        if not sos.tracking_code:
            sos.tracking_code = f"HNX-SOS-{100 + sos.id}"
        if not sos.response_token:
            sos.response_token = secrets.token_urlsafe(12)

    if added_hospitals or added_donors:
        record_audit(
            action="SYSTEM_EXPANDED_14_DISTRICTS",
            details=f"Added {added_hospitals} Kerala district hospitals and {added_donors} registered blood donors.",
            target_type="System",
        )
    db.session.commit()


def ensure_schema_columns():
    """Safely add new columns to existing SQLite databases."""
    if db.engine.dialect.name != "sqlite":
        return
    user_cols = {
        row[1]
        for row in db.session.execute(db.text("PRAGMA table_info(user)")).fetchall()
    }
    if "availability_window" not in user_cols:
        db.session.execute(
            db.text(
                "ALTER TABLE user ADD COLUMN availability_window VARCHAR(80) NOT NULL DEFAULT '24/7 Emergency'"
            )
        )
    if "is_available_now" not in user_cols:
        db.session.execute(
            db.text(
                "ALTER TABLE user ADD COLUMN is_available_now BOOLEAN NOT NULL DEFAULT 1"
            )
        )
    if "latitude" not in user_cols:
        db.session.execute(db.text("ALTER TABLE user ADD COLUMN latitude FLOAT"))
    if "longitude" not in user_cols:
        db.session.execute(db.text("ALTER TABLE user ADD COLUMN longitude FLOAT"))

    hosp_cols = {
        row[1]
        for row in db.session.execute(db.text("PRAGMA table_info(hospital)")).fetchall()
    }
    if "latitude" not in hosp_cols:
        db.session.execute(db.text("ALTER TABLE hospital ADD COLUMN latitude FLOAT"))
    if "longitude" not in hosp_cols:
        db.session.execute(db.text("ALTER TABLE hospital ADD COLUMN longitude FLOAT"))

    sos_cols = {
        row[1]
        for row in db.session.execute(db.text("PRAGMA table_info(emergency_sos)")).fetchall()
    }
    if "tracking_code" not in sos_cols:
        db.session.execute(db.text("ALTER TABLE emergency_sos ADD COLUMN tracking_code VARCHAR(32)"))
    if "response_token" not in sos_cols:
        db.session.execute(db.text("ALTER TABLE emergency_sos ADD COLUMN response_token VARCHAR(48)"))
    if "accepted_donor_name" not in sos_cols:
        db.session.execute(db.text("ALTER TABLE emergency_sos ADD COLUMN accepted_donor_name VARCHAR(120)"))
    if "accepted_eta_minutes" not in sos_cols:
        db.session.execute(db.text("ALTER TABLE emergency_sos ADD COLUMN accepted_eta_minutes INTEGER"))
    if "accepted_at" not in sos_cols:
        db.session.execute(db.text("ALTER TABLE emergency_sos ADD COLUMN accepted_at DATETIME"))
    if "user_latitude" not in sos_cols:
        db.session.execute(db.text("ALTER TABLE emergency_sos ADD COLUMN user_latitude FLOAT"))
    if "user_longitude" not in sos_cols:
        db.session.execute(db.text("ALTER TABLE emergency_sos ADD COLUMN user_longitude FLOAT"))
    if "user_location_label" not in sos_cols:
        db.session.execute(db.text("ALTER TABLE emergency_sos ADD COLUMN user_location_label VARCHAR(120)"))
    db.session.commit()


def sync_viva_demo_donor():
    """Ensure an eligible O+ Viva demo donor exists and reflects DEMO_DONOR_EMAIL / DEMO_DONOR_PHONE."""
    demo_email = os.environ.get("DEMO_DONOR_EMAIL", "").strip().lower() or "donor.kerala@humonexus.in"
    demo_phone = os.environ.get("DEMO_DONOR_PHONE", "").strip() or "+91 98470 11223"

    donor = User.query.filter_by(name="Viva Rapid-Response Donor").first()
    if donor:
        conflict = User.query.filter(User.email == demo_email, User.id != donor.id).first()
        if not conflict:
            donor.email = demo_email
        donor.phone = demo_phone
        donor.blood_group = "O+"
        donor.availability_window = "24/7 Viva Rapid Response"
        donor.is_available_now = True
        donor.last_donation_date = None
    else:
        existing_email = User.query.filter_by(email=demo_email).first()
        if not existing_email:
            lat, lon = deterministic_district_offset("Malappuram", demo_email)
            donor = User(
                name="Viva Rapid-Response Donor",
                email=demo_email,
                phone=demo_phone,
                role="patient",
                blood_group="O+",
                district="Malappuram",
                hospital_id=None,
                last_donation_date=None,
                availability_window="24/7 Viva Rapid Response",
                is_available_now=True,
                latitude=lat,
                longitude=lon,
            )
            donor.set_password("user123")
            db.session.add(donor)
    db.session.commit()


with app.app_context():
    db.create_all()
    ensure_schema_columns()
    seed_database()
    ensure_expanded_kerala_seed()
    sync_viva_demo_donor()


def get_local_lan_ips():
    """Discover non-loopback IPv4 addresses for LAN access from iOS/Android devices."""
    ips = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ips.add(sock.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = info[4][0]
            if not addr.startswith("127."):
                ips.add(addr)
    except OSError:
        pass
    return sorted(ips)


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("FLASK_DEBUG", "true").strip().lower() in ("1", "true", "yes")
    print(f"HUMONEXUS running locally: http://127.0.0.1:{port}")
    for lan_ip in get_local_lan_ips():
        print(f"HUMONEXUS on LAN (iOS/Android/other PCs): http://{lan_ip}:{port}")
    app.run(host=host, port=port, debug=debug)
