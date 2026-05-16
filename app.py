import os
import math
from datetime import datetime, timezone, timedelta
from collections import defaultdict
from urllib.parse import quote_plus
from dotenv import load_dotenv
from flask import Flask, jsonify, request, render_template, abort, session, redirect, url_for, flash
from scraper import scrape_all_sites, REGIONS

load_dotenv()

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "dev-secret-change-in-production")

_supabase_url = os.environ.get("SUPABASE_URL")
_supabase_key = os.environ.get("SUPABASE_ANON_KEY")

try:
    if _supabase_url and _supabase_key:
        from supabase import create_client
        _supabase = create_client(_supabase_url, _supabase_key)
    else:
        _supabase = None
except Exception:
    _supabase = None


@app.context_processor
def inject_user():
    if "user_email" in session:
        return {"current_user": {"email": session["user_email"], "id": session.get("user_id")}}
    return {"current_user": None}


def _time_ago(dt_str):
    try:
        dt = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
        secs = int((datetime.now(timezone.utc) - dt).total_seconds())
        if secs < 60:     return "just now"
        if secs < 3600:   return f"{secs // 60}m ago"
        if secs < 86400:  return f"{secs // 3600}h ago"
        if secs < 172800: return "yesterday"
        if secs < 604800: return f"{secs // 86400}d ago"
        return dt.strftime("%b %d, %Y")
    except Exception:
        return ""

app.jinja_env.filters["time_ago"]  = _time_ago
app.jinja_env.filters["urlencode"] = lambda s: quote_plus(str(s))


def _group_by_date(searches):
    now       = datetime.now(timezone.utc)
    today     = now.date()
    yesterday = (now - timedelta(days=1)).date()
    groups    = defaultdict(list)
    for s in searches:
        try:
            dt = datetime.fromisoformat(s["created_at"].replace("Z", "+00:00"))
            d  = dt.date()
            if d == today:
                key = "Today"
            elif d == yesterday:
                key = "Yesterday"
            elif (today - d).days < 7:
                key = dt.strftime("%A")
            else:
                key = dt.strftime("%B %Y")
        except Exception:
            key = "Earlier"
        groups[key].append(s)
    day_order = ["Today", "Yesterday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    result = [(k, groups[k]) for k in day_order if k in groups]
    for k, v in groups.items():
        if k not in day_order:
            result.append((k, v))
    return result


def _compute_recommendation(results: list) -> dict:
    """Return a dict with index and reason for the best overall product."""
    if not results:
        return {"index": 0, "reason": "Best price"}

    prices   = [r["price"] for r in results]
    min_p    = min(prices)
    max_p    = max(prices)
    p_range  = max_p - min_p or 1

    best_idx   = 0
    best_score = -1

    for i, r in enumerate(results):
        price_score  = 1.0 - (r["price"] - min_p) / p_range
        rating       = r.get("rating") or 0
        rating_score = rating / 5.0
        review_count = r.get("review_count") or 0
        review_score = math.log10(review_count + 1) / 4.0  # ~0–1 for up to 10k reviews

        if rating > 0 or review_count > 0:
            score = 0.35 * price_score + 0.40 * rating_score + 0.25 * review_score
        else:
            score = price_score  # no review data — fall back to price only

        if score > best_score:
            best_score = score
            best_idx   = i

    rec = results[best_idx]
    rating       = rec.get("rating")
    review_count = rec.get("review_count")

    if best_idx == 0 and not rating:
        reason = "Best price available"
    elif rating and review_count:
        reason = f"Rated {rating:.1f}★ by {review_count:,} reviewers at a competitive price"
    elif rating:
        reason = f"Highest-rated option at {rating:.1f}★"
    else:
        reason = "Best value for money"

    return {"index": best_idx, "reason": reason}


def _save_search(user_id, query, region, data):
    if _supabase is None:
        return
    try:
        _supabase.table("searches").insert({
            "user_id":      str(user_id),
            "query":        query,
            "region":       region,
            "result_count": data.get("count", 0),
            "best_price":   data.get("best_price"),
            "currency":     data.get("currency"),
            "symbol":       data.get("symbol"),
            "region_label": data.get("region_label"),
        }).execute()
    except Exception:
        pass


BLOG_POSTS = {
    "introducing-trypriceme": {
        "slug":      "introducing-trypriceme",
        "title":     "Introducing TryPriceMe: real-time price comparison for everyone",
        "tag":       "Product",
        "date":      "May 1, 2026",
        "read_time": "5 min read",
        "subtitle":  "We built TryPriceMe because price comparison tools were either too slow, too cluttered, or locked behind sign-ups. Here's the full story.",
        "template":  "posts/introducing-trypriceme.html",
        "prev":      None,
        "next": {
            "slug":  "scraping-without-getting-blocked",
            "title": "How we scrape 15+ stores without getting blocked",
        },
    },
    "scraping-without-getting-blocked": {
        "slug":      "scraping-without-getting-blocked",
        "title":     "How we scrape 15+ stores without getting blocked",
        "tag":       "Engineering",
        "date":      "Apr 20, 2026",
        "read_time": "8 min read",
        "subtitle":  "Bot detection has gotten sophisticated. Here's how we navigate it with Playwright, stealth patches, and an API fallback for eBay.",
        "template":  "posts/scraping-without-getting-blocked.html",
        "prev": {
            "slug":  "introducing-trypriceme",
            "title": "Introducing TryPriceMe",
        },
        "next": {
            "slug":  "multi-region-support",
            "title": "Multi-region support: searching across 5 countries",
        },
    },
    "multi-region-support": {
        "slug":      "multi-region-support",
        "title":     "Multi-region support: searching across 5 countries at once",
        "tag":       "Product",
        "date":      "Apr 10, 2026",
        "read_time": "6 min read",
        "subtitle":  "Adding UK, India, Australia, and Global meant rethinking currency handling, store architecture, and how to deal with Flipkart's rotating class names.",
        "template":  "posts/multi-region-support.html",
        "prev": {
            "slug":  "scraping-without-getting-blocked",
            "title": "How we scrape 15+ stores without getting blocked",
        },
        "next": {
            "slug":  "whats-next",
            "title": "What's next: price history, alerts, and extensions",
        },
    },
    "whats-next": {
        "slug":      "whats-next",
        "title":     "What's next: price history, alerts, and browser extensions",
        "tag":       "Roadmap",
        "date":      "Apr 1, 2026",
        "read_time": "4 min read",
        "subtitle":  "TryPriceMe's MVP is live. Here's what we're building next: persistent price tracking, drop alerts, a browser extension, and more stores.",
        "template":  "posts/whats-next.html",
        "prev": {
            "slug":  "multi-region-support",
            "title": "Multi-region support: searching across 5 countries",
        },
        "next": None,
    },
}


@app.route("/")
def index():
    return render_template("index.html", page="home")


@app.route("/tool")
def tool():
    return render_template("tool.html", page="tool")


@app.route("/blog")
def blog():
    return render_template("blog.html", page="blog")


@app.route("/blog/<slug>")
def blog_post(slug):
    post = BLOG_POSTS.get(slug)
    if not post:
        abort(404)
    return render_template(post["template"], post=post, page="blog")


@app.route("/contact")
def contact():
    return render_template("contact.html", page="contact")


@app.route("/api/search")
def search():
    product = request.args.get("q", "").strip()
    region  = request.args.get("region", "us").strip().lower()

    if not product:
        return jsonify({"error": "Please enter a product name."}), 400
    if region not in REGIONS:
        region = "us"

    try:
        results = scrape_all_sites(product, region)
    except Exception as e:
        return jsonify({"error": f"Scraping failed: {str(e)}"}), 500

    region_info = REGIONS[region]

    if not results:
        return jsonify({
            "results": [],
            "count": 0,
            "currency": region_info["currency"],
            "symbol": region_info["symbol"],
        })

    prices = [r["price"] for r in results]
    recommendation = _compute_recommendation(results)
    payload = {
        "results": results,
        "count": len(results),
        "best_price": prices[0],
        "avg_price": round(sum(prices) / len(prices), 2),
        "highest_price": prices[-1],
        "currency": region_info["currency"],
        "symbol": region_info["symbol"],
        "region": region,
        "region_label": region_info["label"],
        "recommended_index": recommendation["index"],
        "recommended_reason": recommendation["reason"],
    }
    if "user_id" in session:
        _save_search(session["user_id"], product, region, payload)
    return jsonify(payload)



@app.route("/history")
def history():
    if "user_id" not in session:
        return redirect(url_for("signin"))
    searches = []
    if _supabase:
        try:
            res = _supabase.table("searches") \
                .select("id, query, region, result_count, best_price, symbol, region_label, created_at") \
                .eq("user_id", session["user_id"]) \
                .order("created_at", desc=True) \
                .limit(200) \
                .execute()
            searches = res.data or []
        except Exception:
            pass
    grouped = _group_by_date(searches)
    return render_template("history.html", page="history", grouped=grouped, total=len(searches))


@app.route("/api/history/<search_id>", methods=["DELETE"])
def delete_search(search_id):
    if "user_id" not in session:
        return jsonify({"error": "Unauthorized"}), 401
    if _supabase is None:
        return jsonify({"error": "Not configured"}), 500
    try:
        _supabase.table("searches") \
            .delete() \
            .eq("id", search_id) \
            .eq("user_id", session["user_id"]) \
            .execute()
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/history", methods=["DELETE"])
def clear_history():
    if "user_id" not in session:
        return jsonify({"error": "Unauthorized"}), 401
    if _supabase is None:
        return jsonify({"error": "Not configured"}), 500
    try:
        _supabase.table("searches") \
            .delete() \
            .eq("user_id", session["user_id"]) \
            .execute()
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/auth/signup", methods=["GET", "POST"])
def signup():
    if "user_email" in session:
        return redirect(url_for("tool"))
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")
        if not email or not password:
            flash("Email and password are required.", "error")
            return render_template("auth/signup.html", page=None)
        if _supabase is None:
            flash("Auth service is not configured.", "error")
            return render_template("auth/signup.html", page=None)
        try:
            res = _supabase.auth.sign_up({"email": email, "password": password})
            if res.session:
                session["access_token"] = res.session.access_token
                session["user_email"] = res.user.email
                session["user_id"] = res.user.id
                return redirect(url_for("tool"))
            flash("Account created! Check your email to confirm your account.", "success")
        except Exception as e:
            flash(str(e), "error")
    return render_template("auth/signup.html", page=None)


@app.route("/auth/signin", methods=["GET", "POST"])
def signin():
    if "user_email" in session:
        return redirect(url_for("tool"))
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")
        if not email or not password:
            flash("Email and password are required.", "error")
            return render_template("auth/signin.html", page=None)
        if _supabase is None:
            flash("Auth service is not configured.", "error")
            return render_template("auth/signin.html", page=None)
        try:
            res = _supabase.auth.sign_in_with_password({"email": email, "password": password})
            session["access_token"] = res.session.access_token
            session["user_email"] = res.user.email
            session["user_id"] = res.user.id
            return redirect(url_for("tool"))
        except Exception as e:
            flash(str(e), "error")
    return render_template("auth/signin.html", page=None)


@app.route("/auth/signout")
def signout():
    if _supabase and "access_token" in session:
        try:
            _supabase.auth.sign_out()
        except Exception:
            pass
    session.clear()
    return redirect(url_for("index"))


if __name__ == "__main__":
    print("Starting TryPriceMe at http://localhost:5000")
    app.run(debug=True, port=5000)
