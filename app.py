import os
import uuid
from datetime import datetime
from decimal import Decimal
from flask import Flask, render_template, request, redirect, url_for, session, flash
from werkzeug.security import generate_password_hash, check_password_hash
import boto3
from botocore.exceptions import ClientError

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "change-this-secret-key-in-prod")

# AWS Configuration (uses EC2 IAM Role automatically)
AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1")
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "arn:aws:sns:ap-south-1:123456789012:TravelGoNotifications")

dynamodb = boto3.resource("dynamodb", region_name=AWS_REGION)
sns = boto3.client("sns", region_name=AWS_REGION)

users_table = dynamodb.Table("TravelGoUsers")
bookings_table = dynamodb.Table("TravelGoBookings")

# Sample catalog data (can later be moved to DynamoDB)
CATALOG = {
    "bus": [
        {"id": "B101", "name": "Orange Travels Volvo", "route": "Hyderabad - Tirupati", "time": "21:00", "price": 1200},
        {"id": "B102", "name": "APSRTC Garuda Plus", "route": "Bangalore - Tirupati", "time": "22:30", "price": 850},
    ],
    "train": [
        {"id": "T201", "name": "Vande Bharat Express", "route": "Secunderabad - Tirupati", "time": "06:00", "price": 1650},
        {"id": "T202", "name": "Padmavathi Express", "route": "Hyderabad - Tirupati", "time": "18:30", "price": 720},
    ],
    "flight": [
        {"id": "F301", "name": "IndiGo 6E-412", "route": "Hyderabad - Tirupati", "time": "09:15", "price": 4200},
        {"id": "F302", "name": "Air India AI-541", "route": "Delhi - Tirupati", "time": "13:45", "price": 6800},
    ],
    "hotel": [
        {"id": "H401", "name": "Taj Tirupati", "location": "Tirupati", "tier": "luxury", "price": 8500},
        {"id": "H402", "name": "Marasa Sarovar Premiere", "location": "Tirupati", "tier": "luxury", "price": 5500},
        {"id": "H403", "name": "Hotel Bliss Residency", "location": "Tirupati", "tier": "budget", "price": 1800},
        {"id": "H404", "name": "Pai Viceroy Inn", "location": "Tirupati", "tier": "budget", "price": 2200},
    ],
}


def send_sns_notification(subject, message):
    try:
        sns.publish(
            TopicArn=SNS_TOPIC_ARN,
            Subject=subject,
            Message=message,
        )
    except ClientError as e:
        print(f"SNS Error: {e}")


def find_item(category, item_id):
    return next((i for i in CATALOG.get(category, []) if i["id"] == item_id), None)


@app.route("/")
def index():
    category = request.args.get("category", "bus")
    query = request.args.get("q", "").lower()
    hotel_tier = request.args.get("tier", "all")

    items = CATALOG.get(category, [])
    if query:
        items = [
            i for i in items
            if query in i.get("name", "").lower()
            or query in i.get("route", "").lower()
            or query in i.get("location", "").lower()
        ]
    if category == "hotel" and hotel_tier in ("luxury", "budget"):
        items = [i for i in items if i.get("tier") == hotel_tier]

    return render_template("index.html", category=category, items=items, query=query, hotel_tier=hotel_tier)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        email = request.form["email"].strip().lower()
        name = request.form["name"].strip()
        password = request.form["password"]

        try:
            existing = users_table.get_item(Key={"email": email}).get("Item")
            if existing:
                flash("Email is already registered.", "warning")
                return redirect(url_for("register"))

            users_table.put_item(
                Item={
                    "email": email,
                    "name": name,
                    "password_hash": generate_password_hash(password),
                    "created_at": datetime.utcnow().isoformat(),
                }
            )
            flash("Registration successful! Please log in.", "success")
            return redirect(url_for("login"))
        except ClientError as e:
            flash(f"Database error: {e.response['Error']['Message']}", "danger")

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form["email"].strip().lower()
        password = request.form["password"]

        try:
            user = users_table.get_item(Key={"email": email}).get("Item")
            if user and check_password_hash(user["password_hash"], password):
                session["user_email"] = user["email"]
                session["user_name"] = user["name"]
                flash(f"Welcome back, {user['name']}!", "success")
                return redirect(url_for("index"))
            flash("Invalid email or password.", "danger")
        except ClientError as e:
            flash(f"Database error: {e.response['Error']['Message']}", "danger")

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("login"))


@app.route("/bus/<item_id>/seats", methods=["GET", "POST"])
def bus_seats(item_id):
    if "user_email" not in session:
        flash("Please log in to select seats and book.", "warning")
        return redirect(url_for("login"))

    bus = find_item("bus", item_id)
    if not bus:
        flash("Bus not found.", "danger")
        return redirect(url_for("index", category="bus"))

    if request.method == "POST":
        selected_seats = request.form.getlist("seats")
        if not selected_seats:
            flash("Please select at least one seat.", "warning")
            return redirect(url_for("bus_seats", item_id=item_id))

        total_price = bus["price"] * len(selected_seats)
        booking_id = str(uuid.uuid4())[:8].upper()
        create_booking(booking_id, "bus", bus["name"], bus["route"], total_price, seats=", ".join(selected_seats))
        return redirect(url_for("bookings"))

    # Generate 20 seats (A1..A5, B1..B5, C1..C5, D1..D5)
    seats = [f"{row}{num}" for row in ["A", "B", "C", "D"] for num in range(1, 6)]
    return render_template("bus_seats.html", bus=bus, seats=seats)


@app.route("/book/<category>/<item_id>", methods=["POST"])
def book_item(category, item_id):
    if "user_email" not in session:
        flash("Please log in to book.", "warning")
        return redirect(url_for("login"))

    item = find_item(category, item_id)
    if not item:
        flash("Item not found.", "danger")
        return redirect(url_for("index", category=category))

    booking_id = str(uuid.uuid4())[:8].upper()
    details = item.get("route") or f"{item.get('location')} ({item.get('tier', '').title()})"
    create_booking(booking_id, category, item["name"], details, item["price"])
    return redirect(url_for("bookings"))


def create_booking(booking_id, category, title, details, price, seats="N/A"):
    booking = {
        "user_email": session["user_email"],
        "booking_id": booking_id,
        "category": category,
        "title": title,
        "details": details,
        "seats": seats,
        "price": Decimal(str(price)),
        "status": "CONFIRMED",
        "booked_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
    }
    bookings_table.put_item(Item=booking)

    msg = (
        f"Hello {session['user_name']},\n\n"
        f"Your TravelGo booking is CONFIRMED!\n"
        f"Booking ID: {booking_id}\n"
        f"Type: {category.upper()}\n"
        f"Service: {title}\n"
        f"Details: {details}\n"
        f"Seats: {seats}\n"
        f"Total Amount: INR {price}\n"
    )
    send_sns_notification(f"TravelGo Booking Confirmed - {booking_id}", msg)
    flash(f"Booking {booking_id} confirmed! Email notification sent.", "success")


@app.route("/bookings")
def bookings():
    if "user_email" not in session:
        flash("Please log in to view your bookings.", "warning")
        return redirect(url_for("login"))

    response = bookings_table.query(
        KeyConditionExpression=boto3.dynamodb.conditions.Key("user_email").eq(session["user_email"])
    )
    user_bookings = sorted(response.get("Items", []), key=lambda x: x["booked_at"], reverse=True)
    return render_template("bookings.html", bookings=user_bookings)


@app.route("/cancel/<booking_id>", methods=["POST"])
def cancel_booking(booking_id):
    if "user_email" not in session:
        return redirect(url_for("login"))

    bookings_table.update_item(
        Key={"user_email": session["user_email"], "booking_id": booking_id},
        UpdateExpression="SET #s = :status",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":status": "CANCELLED"},
    )

    msg = (
        f"Hello {session['user_name']},\n\n"
        f"Your TravelGo booking ({booking_id}) has been CANCELLED.\n"
        f"If this was not requested by you, please contact support."
    )
    send_sns_notification(f"TravelGo Booking Cancelled - {booking_id}", msg)
    flash(f"Booking {booking_id} cancelled. Cancellation alert sent.", "info")
    return redirect(url_for("bookings"))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)