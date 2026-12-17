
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
SURFACE_TYPES=('lake_or_pond','reservoir','tank','stream','canal','river','pond','water_body','lake',
    'pond_or_tank','storage_tank','farm_pond','water_tower','check_dam','water_works')
WKT={'geometry','access_geometry','extraction_geometry'}
ANSWERS={'water':('yes','no','unknown'), 'access':('yes','no','unknown'),
    'approach':('none','narrow','blocked','unknown'),'permission':('yes','no','unknown')}
SCHEMA='''
CREATE TABLE IF NOT EXISTS registered_sources (source_id TEXT PRIMARY KEY, source_name TEXT NOT NULL, 
    source_type TEXT NOT NULL, latitude REAL NOT NULL, longitude REAL NOT NULL, locality TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS inspections(inspection_id INT PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL,
    observed_at TEXT NOT NULL, reviewer_id TEXT, review_status TEXT NOT NULL, water TEXT NOT NULL, access TEXT NOT NULL,
    approach TEXT NOT NULL, permission TEXT NOT NULL, extraction_lon REAL, litres REAL,
    rate_lpm REAL, note TEXT);
CREATE INDEX IF NOT EXISTS inspections_by_source ON inspections(source_id,observed_at);
'''


def utcnow():
    return datetime.now(timezone.utc)


def to_float(value):

    try:
        number=float(str(value).strip())
    except(TypeError, ValueError):
        return none
    return number if math.isfinite(number) else None 


def valid_point(lat,lon):

    lat,lon=to_float(lat), to_float(lon)
    ok=lat is not None and lon is not None and -90<=lat<=90 and -180<=lon<=180 and (lat,lon)!=(0,0)
    return (lat,lon) if ok else None


def parse_time