"""
Run the live bot at 15:58 ET and 16:15 ET on trading days.
This script CALLS run_live_bot.py (subprocess) at those times — you run this once and leave it running.

Usage (from the same directory as run_live_bot.py and all live_*.py files):
  python run_scheduler.py

Ensure IB Gateway is running (paper, port 4002) before 15:58.
Uses ET timezone; checks every 30s.
"""
import time
import subprocess
import sys
import os
from datetime import datetime
import pytz

ET = pytz.timezone("America/New_York")
SCRIPT = os.path.join(os.path.dirname(__file__), "run_live_bot.py")
RUN_1558 = (15, 57)
RUN_1615 = (16, 15)


def run_1558():
    print(f"[{datetime.now(ET).isoformat()}] Running 15:58 job...")
    subprocess.run([sys.executable, SCRIPT, "--at-1558"], cwd=os.path.dirname(__file__))


def run_1615():
    print(f"[{datetime.now(ET).isoformat()}] Running 16:15 job...")
    subprocess.run([sys.executable, SCRIPT, "--at-1615"], cwd=os.path.dirname(__file__))


def main():
    last_1558 = None
    last_1615 = None
    print("Scheduler started. 15:58 ET and 16:15 ET daily. Ctrl+C to stop.")
    while True:
        now = datetime.now(ET)
        hm = (now.hour, now.minute)
        if hm == RUN_1558 and last_1558 != now.date():
            run_1558()
            last_1558 = now.date()
        if hm == RUN_1615 and last_1615 != now.date():
            run_1615()
            last_1615 = now.date()
        time.sleep(30)


if __name__ == "__main__":
    main()
