#!/usr/bin/env python3
"""
nvme_temp_monitor.py — Refined btop-style NVMe monitor
Requires: smartmontools (v7.0+)
Run with: sudo python3 nvme_temp_monitor.py
"""

import curses
import subprocess
import json
import time
import glob
import sys
import os
from collections import deque

# ── config ────────────────────────────────────────────────────────────────────
REFRESH_INTERVAL = 2          # seconds between polls
HISTORY_LEN      = 120        # data-points kept per drive
WARN_TEMP        = 55         # °C → yellow
CRIT_TEMP        = 70         # °C → red

# block chars for the graph (low→high density)
BARS = " ▂▃▄▅▆▇█"

# ── colour pair IDs ───────────────────────────────────────────────────────────
C_TITLE  = 1
C_BORDER = 2
C_LABEL  = 3
C_COOL   = 4   # normal temp
C_WARN   = 5   # warm
C_HOT    = 6   # critical
C_DIM    = 7
C_AXIS   = 8

# ─────────────────────────────────────────────────────────────────────────────
def check_root():
    """Ensure script is run with sudo/root privileges."""
    if os.geteuid() != 0:
        print("Error: This script must be run with sudo to access NVMe SMART data.")
        sys.exit(1)

def find_drives():
    """Return list of unique NVMe controllers (e.g., /dev/nvme0)."""
    # We look for the base controllers, not the namespaces (nvme0n1) 
    # to avoid redundant polling.
    drives = sorted(glob.glob("/dev/nvme[0-9]"))
    return drives if drives else []

def read_temp(device: str) -> float | None:
    """Query smartctl using JSON output for the composite temperature."""
    try:
        # -j flag outputs JSON (supported in smartmontools 7.0+)
        out = subprocess.check_output(
            ["smartctl", "-a", device, "-j"],
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).decode('utf-8')
        
        data = json.loads(out)
        
        # Path for NVMe JSON structure
        # temperature is usually in Celsius by default in the JSON output
        temp = data.get('nvme_smart_health_information_log', {}).get('temperature')
        
        if temp is not None:
            return float(temp)
    except Exception:
        return None
    return None

def temp_colour(stdscr, temp: float | None) -> int:
    if temp is None:
        return curses.color_pair(C_DIM)
    if temp >= CRIT_TEMP:
        return curses.color_pair(C_HOT) | curses.A_BOLD
    if temp >= WARN_TEMP:
        return curses.color_pair(C_WARN) | curses.A_BOLD
    return curses.color_pair(C_COOL)

# ─────────────────────────────────────────────────────────────────────────────
def draw(stdscr, drives, histories, last_temps, tick):
    stdscr.erase()
    H, W = stdscr.getmaxyx()

    # ── top bar ──────────────────────────────────────────────────────────────
    title = "  NVMe Temperature Monitor (JSON)  "
    hint  = " q quit │ r refresh "
    stdscr.attron(curses.color_pair(C_TITLE) | curses.A_BOLD)
    stdscr.addstr(0, 0, " " * W)
    stdscr.addstr(0, max(0, (W - len(title)) // 2), title[:W])
    stdscr.addstr(0, max(0, W - len(hint) - 1), hint[:W])
    stdscr.attroff(curses.color_pair(C_TITLE) | curses.A_BOLD)

    # ── per-drive panels ──────────────────────────────────────────────────────
    n = len(drives)
    if n == 0:
        stdscr.addstr(2, 2, "No NVMe drives found.")
        stdscr.refresh()
        return

    panel_h = max(6, (H - 3) // n)
    graph_h = panel_h - 4
    
    for i, dev in enumerate(drives):
        top = 1 + i * panel_h
        if top + panel_h > H - 1: break

        temp = last_temps.get(dev)
        hist = histories[dev]
        col  = temp_colour(stdscr, temp)

        # Border
        stdscr.attron(curses.color_pair(C_BORDER))
        try:
            stdscr.addstr(top, 0, "┌" + "─" * (W - 2) + "┐")
            for r in range(top + 1, top + panel_h - 1):
                stdscr.addstr(r, 0, "│")
                stdscr.addstr(r, W - 1, "│")
            stdscr.addstr(top + panel_h - 1, 0, "└" + "─" * (W - 2) + "┘")
        except curses.error: pass
        stdscr.attroff(curses.color_pair(C_BORDER))

        # Device info
        name   = dev.replace("/dev/", "")
        temp_s = f"{temp:.0f}°C" if temp is not None else "N/A"
        label  = f"  {name}"
        stdscr.attron(curses.color_pair(C_LABEL) | curses.A_BOLD)
        stdscr.addstr(top + 1, 1, label[:W - 2])
        stdscr.attroff(curses.color_pair(C_LABEL) | curses.A_BOLD)

        stdscr.attron(col)
        stdscr.addstr(top + 1, 1 + len(label), f"   {temp_s}"[:W - 2 - len(label)])
        stdscr.attroff(col)

        # Scaling logic
        if hist:
            lo, hi = min(hist), max(hist)
        else:
            lo, hi = 20.0, 80.0
        
        display_lo = min(lo, 30.0)
        display_hi = max(hi, 60.0)

        # ── multi-row graph ──────────────────────────────────────────────────
        spark_row = top + 2
        spark_col = 3
        avail_w   = W - spark_col - 10

        if avail_w > 4 and graph_h >= 1:
            for row_idx in range(graph_h):
                row_y = spark_row + row_idx
                if row_y >= top + panel_h - 1: break

                # 1.0 at top row, decreases as we go down
                row_frac = 1.0 - (row_idx / graph_h)
                row_thresh = display_lo + row_frac * (display_hi - display_lo)

                row_str = []
                samples = list(hist)[-avail_w:]
                samples = [0.0] * (avail_w - len(samples)) + samples 

                for v in samples:
                    # Logic for determining block density per row
                    frac = (v - display_lo) / max(display_hi - display_lo, 1)
                    row_top_limit = 1.0 - (row_idx / graph_h)
                    row_btm_limit = 1.0 - ((row_idx + 1) / graph_h)
                    
                    if frac >= row_top_limit:
                        char_idx = len(BARS) - 1 # full block
                    elif frac <= row_btm_limit:
                        char_idx = 0 # empty
                    else:
                        # partial block calculation
                        rel_frac = (frac - row_btm_limit) / (row_top_limit - row_btm_limit)
                        char_idx = min(int(rel_frac * (len(BARS) - 1)), len(BARS) - 1)
                    
                    row_str.append(BARS[char_idx])

                # Color based on temperature of the row
                if row_thresh >= CRIT_TEMP: row_col = curses.color_pair(C_HOT)
                elif row_thresh >= WARN_TEMP: row_col = curses.color_pair(C_WARN)
                else: row_col = curses.color_pair(C_COOL)

                try:
                    stdscr.attron(row_col)
                    stdscr.addstr(row_y, spark_col, "".join(row_str))
                    stdscr.attroff(row_col)
                except curses.error: pass

            # Axis labels
            ax_col = spark_col + avail_w + 1
            stdscr.attron(curses.color_pair(C_AXIS))
            try:
                stdscr.addstr(spark_row, ax_col, f"{display_hi:.0f}°")
                stdscr.addstr(spark_row + graph_h - 1, ax_col, f"{display_lo:.0f}°")
            except curses.error: pass
            stdscr.attroff(curses.color_pair(C_AXIS))

    # ── status bar ────────────────────────────────────────────────────────────
    status = f" Update: {time.strftime('%H:%M:%S')}  Refresh: {REFRESH_INTERVAL}s  "
    stdscr.attron(curses.color_pair(C_TITLE))
    try:
        stdscr.addstr(H - 1, 0, status.ljust(W - 1)[:W-1])
    except curses.error: pass
    stdscr.attroff(curses.color_pair(C_TITLE))
    stdscr.refresh()

# ─────────────────────────────────────────────────────────────────────────────
def main(stdscr):
    curses.curs_set(0)
    curses.start_color()
    curses.use_default_colors()

    # Init colors
    curses.init_pair(C_TITLE,  curses.COLOR_BLACK,  curses.COLOR_CYAN)
    curses.init_pair(C_BORDER, curses.COLOR_CYAN,   -1)
    curses.init_pair(C_LABEL,  curses.COLOR_WHITE,  -1)
    curses.init_pair(C_COOL,   curses.COLOR_GREEN,  -1)
    curses.init_pair(C_WARN,   curses.COLOR_YELLOW, -1)
    curses.init_pair(C_HOT,    curses.COLOR_RED,    -1)
    curses.init_pair(C_DIM,    curses.COLOR_WHITE,  -1)
    curses.init_pair(C_AXIS,   curses.COLOR_CYAN,   -1)

    stdscr.nodelay(True)
    stdscr.timeout(200)

    drives = find_drives()
    histories = {d: deque(maxlen=HISTORY_LEN) for d in drives}
    last_temps = {}
    tick = 0
    last_poll = 0.0

    while True:
        key = stdscr.getch()
        if key in (ord('q'), ord('Q'), 27): break
        if key in (ord('r'), ord('R')): last_poll = 0

        now = time.time()
        if now - last_poll >= REFRESH_INTERVAL:
            last_poll = now
            tick += 1
            for dev in drives:
                t = read_temp(dev)
                last_temps[dev] = t
                if t is not None:
                    histories[dev].append(t)

        draw(stdscr, drives, histories, last_temps, tick)

if __name__ == "__main__":
    check_root()
    try:
        curses.wrapper(main)
    except KeyboardInterrupt:
        pass
    print("\nMonitor stopped. Stay cool! ❄️")
