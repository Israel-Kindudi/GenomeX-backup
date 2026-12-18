# quick_debug.py
import logging
import time
import sys

logging.basicConfig(level=logging.DEBUG,
                    format='%(asctime)s [%(levelname)s] %(message)s')

CSV = r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\data\forex_data\OHLC_XAUUSD_i_M5.csv"

print("STEP 1: Loading CSV...")
t0 = time.time()
from quant_bt.data.mt5_loader import MT5CSVLoader, LoadConfig
df = MT5CSVLoader(LoadConfig()).load(CSV)
print(f"  Loaded {len(df)} bars in {time.time()-t0:.2f}s")

print("\nSTEP 2: Creating feed...")
t0 = time.time()
from quant_live.config import FeedConfig
from quant_live.data_feed import SimFeed

feed_cfg = FeedConfig(
    source='sim',
    sim_data_path=CSV,
    sim_speed=100.0,        # 100x speed
    symbol='XAUUSD_i',
    timeframe='M5',
)
feed = SimFeed(feed_cfg)
print(f"  Feed created in {time.time()-t0:.2f}s")

print("\nSTEP 3: Streaming first 5 bars...")
t0 = time.time()
count = 0
for bar in feed.stream():
    count += 1
    print(f"  Bar {count}: ts={bar['timestamp']} close={bar['close']:.2f}")
    if count >= 5:
        break
feed.stop()
print(f"  5 bars streamed in {time.time()-t0:.2f}s")

print("\nSTEP 4: Creating engine...")
t0 = time.time()
from quant_live.config import LiveConfig
from quant_live.engine import LiveEngine

cfg = LiveConfig()
cfg.feed = feed_cfg
cfg.recording.output_dir = 'live_data/debug'
engine = LiveEngine(cfg)
print(f"  Engine created in {time.time()-t0:.2f}s")

print("\nSTEP 5: Manual bar processing (3 bars)...")
t0 = time.time()
count = 0
for bar in feed.stream():
    count += 1
    engine._process_bar(bar)
    print(f"  Processed bar {count}")
    if count >= 3:
        break
print(f"  3 bars processed in {time.time()-t0:.2f}s")

print("\n✓ All steps passed")