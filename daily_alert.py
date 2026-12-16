# Entry point for the daily job: scrape -> match against subscriptions -> email.
# Called by app.py's /run-daily-alert route (triggered daily by a Render
# Cron Job; runs in a background thread), since the app process is the only
# one with access to the persistent disk the database lives on.

import sys

import mailer
import models
import scraper


def _build_tables(conn):
    models.init_db(conn)


def _searchable(ad):
    return f"{ad['title']} {ad['service_type']}".lower()


def _filter_ads(conn, ads):
    # salons reuse a listing (same edit_id) and rewrite it for a different
    # offering, so a listing counts as new when it's never been seen OR its
    # title/service type changed since. Returns (ad, previous) pairs, with
    # previous None for a never-seen listing.
    fresh = []

    for ad in ads:
        stored = models.select_ad(conn, ad["edit_id"])

        if stored is None:
            fresh.append((ad, None))
        elif _searchable(stored) != _searchable(ad):
            fresh.append((ad, dict(stored)))

    return fresh


def _save_ads(conn, fresh):
    for ad, previous in fresh:
        if previous is None:
            models.insert_ad(conn, **ad)
        else:
            models.update_ad(conn, **ad)

    conn.commit()


def _keywords_match(data, text):
    # a user with no include keywords matches everything in their city
    # (subject to exclude), per the "exclude only" signup case
    included = not data["include"] or any(kw in text for kw in data["include"])
    excluded = any(kw in text for kw in data["exclude"])

    return included and not excluded


def _get_relevant_users(conn, fresh):
    users = models.select_all_users(conn)

    user_keywords = {}
    for row in users:
        data = user_keywords.setdefault(row["email"], {"city": row["city"], "include": [], "exclude": []})
        data[row["keyword_type"]].append(row["keyword"].lower())

    matches = {}

    for ad, previous in fresh:
        for email, data in user_keywords.items():
            if data["city"] != ad["city"]:
                continue

            if not _keywords_match(data, _searchable(ad)):
                continue

            # a rewritten listing only alerts someone it newly matches, so
            # date-only edits ("Saturday, Dec. 19") don't re-alert weekly
            if previous is not None and _keywords_match(data, _searchable(previous)):
                continue

            matches.setdefault(email, [])

            if ad not in matches[email]:
                matches[email].append(ad)

    return matches


class AlertRunError(RuntimeError):
    # carries what the run did so far, so a failed run is still recorded
    def __init__(self, message, details):
        super().__init__(message)
        self.details = details


def _mask(email):
    # the status page is secret-gated, but there's no need to store full
    # subscriber addresses in a second place
    name, _, domain = email.partition("@")
    return f"{name[:2]}***@{domain}"


def _send_alerts(matches):
    failures = {}

    for email, ads in matches.items():
        try:
            mailer.write_email(email, ads)
        except Exception as e:
            # one bad address or a transient SMTP error shouldn't stop
            # everyone else in the batch from getting their alert
            print(f"Failed to send alert to {email}: {e}", file=sys.stderr)
            failures[_mask(email)] = repr(e)

    return failures


def main():
    # returns what the run did; raises if something that should have
    # happened didn't, so the run is recorded as failed
    conn = models.get_connection()
    _build_tables(conn)

    all_ads = scraper.loop_cities()

    details = {"scraped_per_city": {}, "scraped_ids": sorted(int(ad["edit_id"]) for ad in all_ads)}
    for ad in all_ads:
        details["scraped_per_city"][ad["city"]] = details["scraped_per_city"].get(ad["city"], 0) + 1

    if not all_ads:
        # every city coming back empty means the scrape broke (site changed
        # or blocked us), not that there's nothing posted anywhere
        raise AlertRunError("scraped 0 listings across all cities", details)

    fresh = _filter_ads(conn, all_ads)
    details["new_ids"] = sorted(int(ad["edit_id"]) for ad, previous in fresh if previous is None)
    details["changed_ids"] = sorted(int(ad["edit_id"]) for ad, previous in fresh if previous is not None)

    _save_ads(conn, fresh)

    matches = _get_relevant_users(conn, fresh)
    details["matched"] = {_mask(email): [int(ad["edit_id"]) for ad in m] for email, m in matches.items()}

    failures = _send_alerts(matches)
    details["send_failures"] = failures

    # once everyone's been tried, a failed send fails the run
    if failures:
        raise AlertRunError(f"{len(failures)} of {len(matches)} alert emails failed to send", details)

    return details


if __name__ == "__main__":
    main()
