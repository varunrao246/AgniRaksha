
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


def parse_time(text):

    try:
        moment=datetime.fromisoformat(str(text).strip().replace('Z','+00:00'))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def metres(lat1,lon1,lat2,lon2):

    p1,p2=math.radians(lat1),math.radians(lat2)
    a=math.sin((p2-p1)/2)**2+math.cos(p1)*math.cos(p2)*math.sin(math.radians(lon2-lon1)/2)**2
    return 12742000*math.asin(math.sqrt(a))


class Database:


    def __init__(self,path,readonly=False):
        target=f'{Path(path).resolve().as_uri()}?mode=ro' if readonly else str(path)
        self.con=sqlite3.connect(target,uri=readonly,check_same_thread=False)
        self.con.row_factory=sqlite3.Row 
        self.lock=threading.Lock()

    def rows(self,sql,args=()):
        with self.lock:
            return [dict(row) for row in self.con.execute(sql,list(args))]


class TileStore(Database):


    def __init__(self,path):
        super().__init__(path,readonly=True)
        self.meta={r['name']:r['value'] for r in self.rows('SELECT name, value FROM metadata')}
        sample,fmt=self.rows('SELECT tile_data FROM tiles LIMIT 1'), (self.meta.get('format') or '').lower()
        if fmt not in ('png','') or not sample or not bytes (sample[0]['tile_data']).startswith(b'\x89PNG'):
            raise ValueError(f'unsupported or empty tile format"{fmt or "unknown"}";PNG tiles required')
        self.minzoom, self.maxzoom=int(self.meta.get('minzoom',0)), int(self.meta.get('maxzoom',14))
        b=[to_float(v) for v in (self.meta.get('bounds')or'').split(',')][:2]
        self.bounds=[[b[1],b[0]],[b[3],b[2]]] if len(b)==4 and None not in b else None
        c=[to_float(v) for v in (self.meta.get('center')or'').split(',')][:2]
        self.center=(c[1],c[0]) if len(c)==2 and None not in c else None
        self.attribution=self.meta.get('attribution')or '© OpenStreetMap contributors (0DbL)'

    def tile(self,z,x,y):
        if not(self.minzoom<=z<=self.maxzoom and 0<=x<2**z and 0<=y<2**z):
            return None 
        found=self.rows('SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?',
            (z,x,(1 << z)-1-y))
        return bytes(found[0]['tile_data']) if found else None


class Registry(Database):


    def __init__(self,path):
        super().__init__(path,readonly=True)
        tables={r['name'] for r in self.rows("SELECT name FROM sqlite_master WHERE TYPE='table'")}
        have=[r['name'] for r in self.rows('PRAGMA table_info(water_sources)')] if 'water_sources' in tables else[]
        if {'source_id','source_type','latitude','longitude'}-set(have):
            raise ValueError('table water_sources with source_id, source_type, latitude, longitude not found')
        self.cols=[c for c in have if c not in WKT]
        self.history=tables & {'historical_water_observations','reservoir_observations'}