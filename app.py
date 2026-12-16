# Flask web app: signup form, and the token-based manage/unsubscribe page.
# daily_alert.py (the actual scrape-and-email job) runs inside this same
# process, triggered by the /run-daily-alert route.

import json
import os
import threading
import traceback

import requests
from dotenv import load_dotenv
from flask import Flask, flash, redirect, render_template, request
from itsdangerous import BadSignature, URLSafeSerializer

import daily_alert
import models
from scraper import CITIES, CITY_LABELS

load_dotenv()
app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY")
_serializer = URLSafeSerializer(app.secret_key)

models.init_db(models.get_connection())


def _get_forms():
    email = request.form.get("email")
    city = request.form.get("city")
    include_str = request.form.get("include_keywords")
    exclude_str = request.form.get("exclude_keywords")

    return email, city, include_str, exclude_str


def _format_keywords(keywords_str):
    if not keywords_str:
        return []

    return [item.strip() for item in keywords_str.split(',') if item.strip()]


def _decode_token(token):
    try:
        return _serializer.loads(token)
    except BadSignature:
        return None


def _signup_form_valid(email, city, include_str, exclude_str):
    return bool(email) and city in CITIES and (bool(include_str) or bool(exclude_str))


def _insert_keywords(conn, email, city, include_str, exclude_str):
    for keyword in _format_keywords(include_str):
        models.insert_user(conn, email, city, keyword, "include")

    for keyword in _format_keywords(exclude_str):
        models.insert_user(conn, email, city, keyword, "exclude")


def _render_manage_page(email, city, include_keywords, exclude_keywords, token):
    return render_template(
        "change.html",
        email=email,
        city=city,
        include_keywords=include_keywords,
        exclude_keywords=exclude_keywords,
        token=token,
        city_labels=CITY_LABELS,
    )


@app.route("/", methods=["GET", "POST"])
def index():
    if request.method == "POST":
        conn = models.get_connection()

        email, city, include_str, exclude_str = _get_forms()

        if not _signup_form_valid(email, city, include_str, exclude_str):
            return redirect("/")

        _insert_keywords(conn, email, city, include_str, exclude_str)

        conn.commit()

        flash("You're in! We'll email you when an ad matches your preferences.")

        return redirect("/")

    else:
        return render_template("index.html", city_labels=CITY_LABELS)


@app.route("/update", methods=["GET", "POST"])
def update():
    if request.method == "POST":
        conn = models.get_connection()

        token = request.args.get("token")
        old_email = _decode_token(token)

        if not old_email:
            return redirect("/")

        action = request.form.get("action")

        if action == "cancel":
            models.delete_user(conn, old_email)
            conn.commit()
            flash("You've been unsubscribed.")
            return render_template("change.html", unsubscribed=True)

        # below code is for if user modifies subscription

        email, city, include_str, exclude_str = _get_forms()

        if not _signup_form_valid(email, city, include_str, exclude_str):
            return redirect("/")

        # delete all existing entries for user
        # to keep it simple
        models.delete_user(conn, old_email)

        _insert_keywords(conn, email, city, include_str, exclude_str)

        conn.commit()

        flash("Your subscription has been updated.")

        return _render_manage_page(
            email, city, _format_keywords(include_str), _format_keywords(exclude_str), token
        )

    else:
        conn = models.get_connection()

        token = request.args.get("token")
        old_email = _decode_token(token)

        if not old_email:
            return redirect("/")

        rows = models.select_user(conn, old_email)
        email = rows[0]["email"]
        city = rows[0]["city"]
        include_keywords = [row["keyword"] for row in rows if row["keyword_type"] == "include"]
        exclude_keywords = [row["keyword"] for row in rows if row["keyword_type"] == "exclude"]

        return _render_manage_page(email, city, include_keywords, exclude_keywords, token)


def _has_cron_secret():
    secret = request.headers.get("X-Cron-Secret")

    return bool(secret) and secret == os.environ.get("CRON_SECRET")


@app.route("/run-daily-alert", methods=["POST"])
def run_daily_alert():
    if not _has_cron_secret():
        return "forbidden", 403

    # the scrape takes ~40s, longer than gunicorn's 30s request timeout,
    # which was killing the job mid-run - so run it in the background and
    # answer right away with the run's id; /status shows how it went
    if not _alert_lock.acquire(blocking=False):
        return "already running", 409

    run_id = models.start_run(models.get_connection())
    threading.Thread(target=_run_alert_job, args=(run_id,)).start()

    return {"run_id": run_id}, 202


@app.route("/status")
def status():
    if not _has_cron_secret():
        return "forbidden", 403

    runs = []
    for row in models.select_runs(models.get_connection(), 10):
        run = dict(row)
        run["details"] = json.loads(run["details"]) if run["details"] else None
        runs.append(run)

    # ?ad=<edit_id> also shows that listing as the job first stored it, to
    # answer "why wasn't this one sent?"
    ad_id = request.args.get("ad")
    ad = models.select_ad(models.get_connection(), ad_id) if ad_id else None

    return {"runs": runs, "ad": dict(ad) if ad else None}


_alert_lock = threading.Lock()


def _ping_healthcheck(suffix=""):
    healthcheck_url = os.environ.get("HEALTHCHECK_URL")

    if not healthcheck_url:
        return

    try:
        requests.get(healthcheck_url + suffix, timeout=10)
    except requests.RequestException:
        # don't let a healthcheck ping blip turn into a job failure
        pass


def _run_alert_job(run_id):
    conn = models.get_connection()

    try:
        details = daily_alert.main()
    except daily_alert.AlertRunError as e:
        models.finish_run(conn, run_id, "failed", json.dumps(e.details), str(e))
        _ping_healthcheck("/fail")
    except BaseException:
        # BaseException too, so a run killed by the server is still marked
        models.finish_run(conn, run_id, "failed", None, traceback.format_exc())
        _ping_healthcheck("/fail")
        raise
    else:
        models.finish_run(conn, run_id, "ok", json.dumps(details))
        _ping_healthcheck()
    finally:
        _alert_lock.release()
