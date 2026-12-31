#!/usr/bin/env python3
"""Print the daily mean temperatures the dashboard needs as JSON, for its WEATHER_TEMPERATURES variable."""
import json
import os
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import send_energy_email as mail

TIMEZONE = "Europe/Budapest"


def main():
    _, location = mail.report_settings(os.environ)
    if not location:
        print("Hiányzó vagy érvénytelen WEATHER_LATITUDE / WEATHER_LONGITUDE.", file=sys.stderr)
        return 1
    today = datetime.now(ZoneInfo(TIMEZONE)).date()
    try:
        # Two days beyond the forecast, so that it stays complete until the next daily run, even if that one is late.
        temperatures = mail.fetch_temperatures(*location, today - timedelta(days=mail.SIGNATURE_WINDOW),
                                               today + timedelta(days=mail.FORECAST_DAYS + 1), TIMEZONE)
    except mail.WEATHER_ERRORS as exc:
        print(f"Az időjárási adatok nem érhetők el ({mail.weather_failure(exc)}).", file=sys.stderr)
        return 1
    print(json.dumps({day.isoformat(): str(value) for day, value in temperatures.items()}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
