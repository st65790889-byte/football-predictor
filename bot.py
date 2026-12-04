import math
import os

import requests
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

HOME_TEAM, AWAY_TEAM, LEAGUE = range(3)

API_URL = "https://v3.football.api-sports.io"
API_KEY = os.getenv("API_FOOTBALL_KEY")
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")


def api_get(endpoint: str, params: dict) -> list:
    """Call API-Football and return its response list."""
    if not API_KEY:
        raise RuntimeError("The API_FOOTBALL_KEY environment variable is not set.")

    response = requests.get(
        f"{API_URL}/{endpoint}",
        headers={"x-apisports-key": API_KEY},
        params=params,
        timeout=20,
    )
    response.raise_for_status()
    data = response.json()

    if data.get("errors"):
        raise RuntimeError(f"Football API error: {data['errors']}")

    return data.get("response", [])


def find_league(league_name: str) -> tuple[int, int]:
    leagues = api_get("leagues", {"search": league_name})
    if not leagues:
        raise ValueError(f"Could not find league: {league_name}")

    query = league_name.casefold()
    exact_matches = [
        item for item in leagues
        if item["league"]["name"].casefold() == query
    ]
    league = (exact_matches or leagues)[0]

    seasons = league.get("seasons", [])
    if not seasons:
        raise ValueError("No season information was found for that league.")

    current_seasons = [season for season in seasons if season.get("current")]
    season = (current_seasons or seasons)[-1]

    return league["league"]["id"], season["year"]


def find_team(team_name: str, league_id: int, season: int) -> tuple[int, str]:
    teams = api_get(
        "teams",
        {"league": league_id, "season": season, "search": team_name},
    )
    if not teams:
        raise ValueError(f"Could not find team '{team_name}' in that league.")

    query = team_name.casefold()
    exact_matches = [
        item for item in teams
        if item["team"]["name"].casefold() == query
    ]
    team = (exact_matches or teams)[0]["team"]
    return team["id"], team["name"]


def get_recent_averages(team_id: int, league_id: int, season: int) -> tuple[float, float]:
    fixtures = api_get(
        "fixtures",
        {
            "team": team_id,
            "league": league_id,
            "season": season,
            "last": 8,
            "status": "FT",
        },
    )

    goals_for = []
    goals_against = []

    for item in fixtures:
        fixture = item["fixture"]
        if fixture["status"]["short"] != "FT":
            continue

        teams = item["teams"]
        goals = item["goals"]

        if teams["home"]["id"] == team_id:
            scored, conceded = goals["home"], goals["away"]
        else:
            scored, conceded = goals["away"], goals["home"]

        if scored is not None and conceded is not None:
            goals_for.append(scored)
            goals_against.append(conceded)

    if not goals_for:
        raise ValueError("There are no recent finished matches to analyze.")

    return sum(goals_for) / len(goals_for), sum(goals_against) / len(goals_against)


def poisson(mean: float, goals: int) -> float:
    return math.exp(-mean) * (mean ** goals) / math.factorial(goals)


def make_prediction(home_name: str, away_name: str, league_name: str) -> str:
    league_id, season = find_league(league_name)
    home_id, resolved_home_name = find_team(home_name, league_id, season)
    away_id, resolved_away_name = find_team(away_name, league_id, season)

    home_scored, home_conceded = get_recent_averages(home_id, league_id, season)
    away_scored, away_conceded = get_recent_averages(away_id, league_id, season)

    home_mean = max(0.1, (home_scored + away_conceded) / 2)
    away_mean = max(0.1, (away_scored + home_conceded) / 2)

    score_grid = {}
    for home_goals in range(7):
        for away_goals in range(7):
            score_grid[(home_goals, away_goals)] = (
                poisson(home_mean, home_goals) * poisson(away_mean, away_goals)
            )

    total = sum(score_grid.values())
    score_grid = {score: probability / total for score, probability in score_grid.items()}

    home_win = sum(p for (h, a), p in score_grid.items() if h > a)
    draw = sum(p for (h, a), p in score_grid.items() if h == a)
    away_win = sum(p for (h, a), p in score_grid.items() if h < a)

    top_scores = sorted(score_grid.items(), key=lambda item: item[1], reverse=True)[:3]
    scores_text = "\n".join(
        f"• {home_goals}-{away_goals} ({probability:.1%})"
        for (home_goals, away_goals), probability in top_scores
    )

    return (
        f"⚽ *{resolved_home_name} vs {resolved_away_name}*\n"
        f"League: {league_name} ({season})\n\n"
        f"*Estimated 1X2 probabilities*\n"
        f"Home win: {home_win:.1%}\n"
        f"Draw: {draw:.1%}\n"
        f"Away win: {away_win:.1%}\n\n"
        f"*Three possible scores*\n{scores_text}\n\n"
        "_Estimates are based on recent results and are not guarantees._"
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text(
        "Welcome to Football Predictor!\n\nEnter the home team:",
    )
    return HOME_TEAM


async def get_home_team(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["home_team"] = update.message.text.strip()
    await update.message.reply_text("Enter the away team:")
    return AWAY_TEAM


async def get_away_team(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["away_team"] = update.message.text.strip()
    await update.message.reply_text("Enter the league name:")
    return LEAGUE


async def get_league(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    league_name = update.message.text.strip()
    await update.message.reply_text("Analyzing recent match statistics…")

    try:
        prediction = make_prediction(
            context.user_data["home_team"],
            context.user_data["away_team"],
            league_name,
        )
        await update.message.reply_text(prediction, parse_mode="Markdown")
    except Exception as error:
        await update.message.reply_text(f"Could not create a prediction: {error}")

    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text("Prediction cancelled.")
    return ConversationHandler.END


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("The TELEGRAM_BOT_TOKEN environment variable is not set.")

    app = Application.builder().token(BOT_TOKEN).build()

    conversation = ConversationHandler(
        entry_points=[CommandHandler("start", start), CommandHandler("predict", start)],
        states={
            HOME_TEAM: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_home_team)],
            AWAY_TEAM: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_away_team)],
            LEAGUE: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_league)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    app.add_handler(conversation)
    app.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )


if __name__ == "__main__":
    main()
