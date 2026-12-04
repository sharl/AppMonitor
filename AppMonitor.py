# -*- coding: utf-8 -*-
from datetime import datetime as dt
from pathlib import Path
import ctypes
import logging
import logging.handlers
import os
import sys
import threading
import time

from PIL import Image, ImageDraw
from pystray import Icon, Menu, MenuItem
from xdg_base_dirs import xdg_data_home, xdg_state_home
import click
import darkdetect as dd
import psutil

import matplotlib as mpl
mpl.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

from ImageViewer import ImageViewer
from getVRAMInfo import get_vram_info, get_vram_usages

APP_NAME = 'AppMonitor'

# --- 設定項目 ---
PPROCESS_ID = None
PROCESS_NAME = None
CHECK_INTERVAL = 60             # 監視間隔 (秒)
# ----------------
PreferredAppMode = {
    'Light': 0,
    'Dark': 1,
}
# https://github.com/moses-palmer/pystray/issues/130
ctypes.windll['uxtheme.dll'][135](PreferredAppMode[dd.theme()])


def getLogName(name: str) -> Path:
    logdir = Path(xdg_state_home() / Path(APP_NAME))
    os.makedirs(logdir, exist_ok=True)
    return logdir / Path(f'log_{name}.log')


def getFigName(name: str) -> Path:
    logdir = Path(xdg_data_home() / Path(APP_NAME))
    os.makedirs(logdir, exist_ok=True)
    return logdir / Path(f'Fig_{name}.png')


class MonitorApp:
    def __init__(self, logname, figname):
        self.stop_event = threading.Event()
        self.app = None
        self.logname = logname
        self.figname = figname
        self.span_length = 0            # 全期間
        # 初期状態は表示
        self.graph = True
        self.viewer = None
        self.logger = None

        # unit: mebibyte
        self.mem_total = psutil.virtual_memory().total // (1024 * 1024)
        self.vram_total = 0
        vrams = get_vram_info()
        if vrams:
            # use first GPU detected
            self.vram_total = vrams[0].get('vram', 0) // (1024 * 1024)
        self.mem_usage = 0
        self.vram_usage = 0

    def get_total_memory_usage(self, process_name):
        """指定した名前のプロセス（および子プロセス）の合計メモリ使用量(MB)を取得"""
        total_mem = 0
        for proc in psutil.process_iter(['name', 'memory_info']):
            try:
                if proc.info['name'].lower() == process_name.lower():
                    total_mem += proc.info['memory_info'].rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return total_mem / (1024 * 1024)

    def get_total_vram_usage(self, process_name):
        usages, used = get_vram_usages()
        usage = usages[process_name] if process_name in usages else 0
        return usage / (1024 * 1024), used / (1024 * 1024)

    def monitor_loop(self):
        while not self.stop_event.is_set():
            start_time = time.time()
            try:
                self.mem_usage = self.get_total_memory_usage(PROCESS_NAME)
                self.vram_usage, used = self.get_total_vram_usage(PROCESS_NAME)
                self.logger.info(f'{PROCESS_NAME} {int(self.mem_usage)} MB {int(self.vram_usage)} MB {int(used)} MB')
                if self.vram_usage != 0:
                    title = f'{PROCESS_NAME}\nMEM {self.mem_usage:.1f} MB\nVRAM {self.vram_usage:.1f} MB\nUSED {used:.1f} MB'
                else:
                    title = f'{PROCESS_NAME}\nMEM {self.mem_usage:.1f} MB'
                self.app.title = title
                self.app.icon = self.create_image()
                self.plot()
            except Exception as e:
                self.logger.error(f'monitor loop exception: {e}')
            elapsed = time.time() - start_time

            if self.stop_event.wait(CHECK_INTERVAL - elapsed):
                break

    def viewer_loop(self):
        while True:
            if os.path.exists(self.figname):
                break
            time.sleep(1)

        self.viewer = ImageViewer(self.figname)
        self.viewer.mainloop()

    def toggle_graph(self):
        self.graph = not self.graph
        if self.graph:
            self.show_graph()
        else:
            self.hide_graph()

    def show_graph(self):
        if self.viewer:
            self.viewer.show_window()

    def hide_graph(self):
        if self.viewer:
            self.viewer.withdraw()

    def create_image(self):
        width, height, offset, size = 64 * 4, 64 * 4, 10 * 4, 2 * 4
        image = Image.new('RGB', (width, height), (0, 0, 0))
        dc = ImageDraw.Draw(image)

        mem_perc = self.mem_usage / self.mem_total
        vram_perc = self.vram_usage / self.vram_total
        if mem_perc > vram_perc:
            dc.rectangle((0, height - int(height * mem_perc), height, height), fill='blue')
            dc.line([
                (0, height - int(height * vram_perc)),
                (width, height - int(height * vram_perc)),
            ], fill='orange', width=size)
        else:
            dc.rectangle((0, height - int(height * vram_perc), height, height), fill='orange')
            dc.line([
                (0, height - int(height * vram_perc)),
                (width, height - int(height * vram_perc)),
            ], fill='blue', width=size)

        dc.ellipse([offset, offset, width - offset, height - offset], fill=(214, 120, 215))

        return image

    def set_span(self, _, item):
        self.span_length = int(str(item))
        print(f'set span to {self.span_length} times')
        self.plot()

    def span_checked(self, item):
        return self.span_length == int(str(item))

    def plot(self):
        time_data = {}
        vram_data = {}
        used_data = {}
        with open(self.logname) as fd:
            lines = fd.read().splitlines()
            if self.span_length == 0:
                length = len(lines)
            else:
                length = self.span_length
            for line in lines[len(lines) - length:]:
                tmp = line.split()
                if tmp and tmp[2] == '[INFO]':
                    # 0          1        2      3       4   5  6    7  8    9
                    # 2026/11/21 17:44:56 [INFO] run.exe 219 MB 4870 MB 6810 MB
                    _time = dt.strptime(f'{tmp[0]} {tmp[1]}', '%Y/%m/%d %H:%M:%S')
                    time_data[_time] = int(tmp[4])
                    if len(tmp) >= 7:
                        vram_data[_time] = int(tmp[6])
                    if len(tmp) >= 9:
                        used_data[_time] = int(tmp[8])

        if time_data:
            #
            # いろいろ調整中
            #

            # 上下左右余白なし
            mpl.rcParams['axes.xmargin'] = 0
            mpl.rcParams['axes.ymargin'] = 0

            xs = time_data.keys()
            ys = [time_data[tim] for tim in xs]
            vys = [vram_data[tim] if tim in vram_data else 0 for tim in xs]
            uys = [used_data[tim] if tim in used_data else 0 for tim in xs]

            uv_diff = max(uys) - max(vys)
            used_enable = uv_diff > 1000 and max(vys) > 1000
            if used_enable:
                ymax = max(max(ys), max(vys), max(uys))
            elif max(vys):
                ymax = max(max(ys), max(vys))
            else:
                ymax = max(ys)

            fig, ax = plt.subplots(figsize=(16 / 2, 9 / 2))
            ax.set_ylim(0, int(ymax) * 1.1)
            ax.set_ylabel('Memory (MB)', color='b')
            ax.plot(xs, ys, color='b')

            if max(vys):
                v_ylabel_offset = 0.5
                if used_enable:
                    v_ylabel_offset = 0.25

                ax2 = ax.twinx()
                ax2.set_ylim(0, int(ymax * 1.1))
                ax2.set_ylabel('VRAM (MB)', color='tab:orange', y=v_ylabel_offset)
                ax2.fill_between(xs, vys, 0, alpha=0.05, color='tab:orange')
                ax2.plot(xs, vys, label='VRAM', color='tab:orange')

                if used_enable:
                    ax3 = ax.twinx()
                    ax3.set_ylim(0, int(ymax * 1.1))
                    ax3.set_ylabel('USED (MB)', color='tab:red', y=0.75)
                    ax3.fill_between(xs, uys, 0, alpha=0.05, color='tab:red')
                    ax3.plot(xs, uys, color='tab:red')

            ax.xaxis.set_major_formatter(mdates.DateFormatter('%m/%d %H:%M'))
            fig.autofmt_xdate()

            plt.title(f'Memory Consumption {PROCESS_NAME}')
            plt.grid(True)
            plt.tight_layout()

            plt.savefig(self.figname)
            plt.close()

    def stopApp(self, icon, item):
        self.stop_event.set()
        self.app.stop()

    def runApp(self):
        threading.Thread(target=self.monitor_loop, daemon=True).start()
        threading.Thread(target=self.viewer_loop, daemon=True).start()

        # システムトレイアイコンの設定
        self.app = Icon(APP_NAME)

        # 表示期間サブメニュー
        span_length_submenu = []
        for span in range(0, 1440 + 1, 120):
            span_length_submenu.append(
                MenuItem(str(span), self.set_span, checked=lambda x: self.span_checked(x)),
            )

        self.app.menu = Menu(
            MenuItem(f'{PROCESS_NAME} を監視中...', self.toggle_graph, default=True),
            Menu.SEPARATOR,
            MenuItem('Span', Menu(*span_length_submenu)),
            Menu.SEPARATOR,
            # MenuItem('Show', self.show_graph),
            # MenuItem('Hide', self.hide_graph),
            MenuItem('Exit', self.stopApp)
        )
        self.app.icon = self.create_image()
        self.app.run()


@click.command(help='Application Memory Monitor')
@click.option('-i', '--interval', type=int, default=60, help='chech interval (seconds)')
@click.option('-n', '--name', type=str, default=str(), help='target process name (ex. chrome.exe)')
@click.option('-p', '--pid', type=int, default=0, help='target process ID')
def run(pid, name, interval):
    global PROCESS_ID, PROCESS_NAME, CHECK_INTERVAL

    PROCESS_ID = pid
    PROCESS_NAME = name
    CHECK_INTERVAL = interval

    if not PROCESS_NAME and not PROCESS_ID:
        print('Neither --pid nor --name specified', file=sys.stderr)
        exit(1)
    else:
        if PROCESS_ID and not PROCESS_NAME:
            for proc in psutil.process_iter(['pid', 'name']):
                if proc.info['pid'] == PROCESS_ID:
                    PROCESS_NAME = proc.info['name']
                    break

        # logger settings
        basename = PROCESS_NAME.removesuffix('.exe')
        logname = getLogName(basename)
        figname = getFigName(basename)
        logging.basicConfig(
            format='%(asctime)s [%(levelname)s] %(message)s',
            handlers=[
                logging.handlers.RotatingFileHandler(logname, encoding='utf-8', maxBytes=1000000, backupCount=0),
                logging.StreamHandler(),
            ],
            datefmt='%Y/%m/%d %X'
        )
        app = MonitorApp(logname, figname)
        app.logger = logging.getLogger(PROCESS_NAME)
        app.logger.setLevel(logging.DEBUG)
        app.runApp()


if __name__ == '__main__':
    run()
