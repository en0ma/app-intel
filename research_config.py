"""One collection scope, shared by collection and verification."""
import hashlib
import json

COUNTRIES = ('us', 'gb', 'de', 'fr', 'ca', 'au', 'in', 'br', 'jp', 'kr', 'ng', 'za')
PLATFORMS = ('ios', 'android')
TERMS = 'productivity,utilities,finance,health,education,lifestyle,travel,shopping,food,home,caregiving,games,social,music,weather,calendar,reminders,notes,habit tracker,budget,expense tracker,refund tracker,subscriptions,receipt scanner,inventory,home maintenance,meal planner,grocery list,food expiry,fitness,sleep,meditation,medication reminder,pet care,parenting,childcare,elder care,shift work,time tracker,document scanner,screenshot organizer,photo organizer,language learning,transport,parking,car maintenance,energy bills,accessibility,personal safety,event planning'
SEARCH_LIMIT = 20
REVIEW_TARGET = 50


def scope_id(limit: int = SEARCH_LIMIT, reviews: int = REVIEW_TARGET, terms: str = TERMS) -> str:
    return hashlib.sha256(json.dumps([limit, reviews, terms]).encode()).hexdigest()


# An empty or malformed record is preserved but never counts toward the target.
VALID_REVIEW = "typeof(r.body)='text' AND length(trim(r.body))>0 AND typeof(r.stars)='integer' AND r.stars BETWEEN 1 AND 5 AND typeof(r.id)='text' AND length(trim(r.id))>0"
