
import csv
import math
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path 
from types import SimpleNamespace

DATA_DIR=Path(os.environ.get('AGNI_DATA_DIR') or Path(__file__).resolve().parent/'data')
FILES={'tiles':('belagavi_offline_map.mbtiles',),'graph':('belagavi_road.graphml',),
    'water':('agni_raksha_water.sqlite','agni_raksha_water_lite.sqlite'),
    'stations':('fire_stations.csv','fire_stations(1).csv','fire_stations(1).csv')}
    hi