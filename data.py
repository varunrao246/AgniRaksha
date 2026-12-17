"""Agni Raksha data: the four supplied datasets are opened read-only; user observations go to a separate store."""
import csv
import math
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

<<<<<<< HEAD
DATA_DIR=Path(os.environ.get('AGNI_DATA_DIR') or Path(__file__).resolve().parent/'data')
FILES={'tiles':('belagavi_offline_map.mbtiles',),'graph':('belagavi_road.graphml',),
    'water':('agni_raksha_water.sqlite','agni_raksha_water_lite.sqlite'),
    'stations':('fire_stations.csv','fire_stations(1).csv','fire_stations(1).csv')}
SURFACE_TYPES=('lake_or_pond','reservoir','tank','stream','canal','river','pond','water_body','lake',
    'pond_or_tank','storage_tank','farm_pond','water_tower','check_dam','water_works')
WKT={'geometry','access_geometry','extraction_geometry'}
ANSWERS={'water':('yes','no','unknown'), 'access':('yes','no','unknown'),
    'approach':('none','narrow','blocked','unknown'),'permission':('yes','no','unknown')}
WATER_STATUSES=('FULL','LOW','DRY')
SCHEMA='''
CREATE TABLE IF NOT EXISTS registered_sources (source_id TEXT PRIMARY KEY, source_name TEXT NOT NULL, 
    source_type TEXT NOT NULL, latitude REAL NOT NULL, longitude REAL NOT NULL, locality TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS inspections(inspection_id INT PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL,
    observed_at TEXT NOT NULL, reviewer_id TEXT, review_status TEXT NOT NULL, water TEXT NOT NULL, access TEXT NOT NULL,
    approach TEXT NOT NULL, permission TEXT NOT NULL, extraction_lon REAL, litres REAL,
    rate_lpm REAL, note TEXT);
CREATE INDEX IF NOT EXISTS inspections_by_source ON inspections(source_id,observed_at);
=======
DATA_DIR = Path(os.environ.get('AGNI_DATA_DIR') or Path(__file__).resolve().parent / 'data')
FILES = {'tiles': ('belagavi_offline_map.mbtiles',), 'graph': ('belagavi_roads.graphml',),
         'water': ('agni_raksha_water.sqlite', 'agni_raksha_water_lite.sqlite'),
         'stations': ('fire_stations.csv', 'fire_stations(1).csv', 'fire_stations (1).csv')}
SURFACE_TYPES = ('lake_or_pond', 'reservoir', 'tank', 'stream', 'canal', 'river', 'pond', 'water_body', 'lake',
                 'pond_or_tank', 'storage_tank', 'farm_pond', 'water_tower', 'check_dam', 'water_works')
WKT = {'geometry', 'access_geometry', 'extraction_geometry'}  # never loaded; attribute queries only
ANSWERS = {'water': ('yes', 'no', 'unknown'), 'access': ('yes', 'no', 'unknown'),
           'approach': ('none', 'narrow', 'blocked', 'unknown'), 'permission': ('yes', 'no', 'unknown')}
WATER_STATUSES = ('FULL', 'LOW', 'DRY')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS registered_sources (source_id TEXT PRIMARY KEY, source_name TEXT NOT NULL,
  source_type TEXT NOT NULL, latitude REAL NOT NULL, longitude REAL NOT NULL, locality TEXT, created_at TEXT NOT NULL,
  taluk TEXT, authority TEXT, evidence TEXT, remarks TEXT, approval_status TEXT DEFAULT 'PENDING_REVIEW');
CREATE TABLE IF NOT EXISTS inspections (inspection_id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL,
  observed_at TEXT NOT NULL, reviewer_id TEXT, review_status TEXT NOT NULL, water TEXT NOT NULL, access TEXT NOT NULL,
  approach TEXT NOT NULL, permission TEXT NOT NULL, extraction_lat REAL, extraction_lon REAL, litres REAL,
  rate_lpm REAL, note TEXT, water_status TEXT, authority TEXT, evidence TEXT);
CREATE INDEX IF NOT EXISTS inspections_by_source ON inspections (source_id, observed_at);
CREATE INDEX IF NOT EXISTS reg_approval_idx ON registered_sources (approval_status);
CREATE TABLE IF NOT EXISTS lake_projects (project_name TEXT PRIMARY KEY, urban_local_body TEXT NOT NULL,
  project_type TEXT, estimated_cost_crore_inr REAL, official_project_milestone TEXT, source_title TEXT,
  source_date TEXT, latitude REAL, longitude REAL, operational_status TEXT NOT NULL, operational_note TEXT);
>>>>>>> origin/main
'''


def utcnow():
    return datetime.now(timezone.utc)


def to_float(value):
    """Parse a number defensively: NULL, blanks and junk become None, never 0."""
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def valid_point(lat, lon):
    """(lat, lon) in WGS84 order, or None for missing, out-of-range or 0,0 coordinates."""
    lat, lon = to_float(lat), to_float(lon)
    ok = lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0, 0)
    return (lat, lon) if ok else None


def parse_time(text):
    """ISO date or datetime -> timezone-aware datetime (UTC when no zone is given), else None."""
    try:
        moment = datetime.fromisoformat(str(text).strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def metres(lat1, lon1, lat2, lon2):
    """Great-circle (air) distance. It only bounds searches; it never stands in for a road route."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 12742000 * math.asin(math.sqrt(a))


class Database:
    """SQLite connection shared by UI threads; the lock keeps each statement and write atomic."""

    def __init__(self, path, readonly=False):
        target = f'{Path(path).resolve().as_uri()}?mode=ro' if readonly else str(path)
        self.con = sqlite3.connect(target, uri=readonly, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.lock = threading.Lock()

    def rows(self, sql, args=()):
        with self.lock:
            return [dict(row) for row in self.con.execute(sql, list(args))]


class TileStore(Database):
    """Read-only MBTiles basemap: tiles are stored in TMS row order and served as XYZ PNG."""

    def __init__(self, path):
        super().__init__(path, readonly=True)
        self.meta = {r['name']: r['value'] for r in self.rows('SELECT name, value FROM metadata')}
        sample, fmt = self.rows('SELECT tile_data FROM tiles LIMIT 1'), (self.meta.get('format') or '').lower()
        if fmt not in ('png', '') or not sample or not bytes(sample[0]['tile_data']).startswith(b'\x89PNG'):
            raise ValueError(f'unsupported or empty tile format "{fmt or "unknown"}"; PNG tiles required')
        self.minzoom, self.maxzoom = int(self.meta.get('minzoom', 0)), int(self.meta.get('maxzoom', 14))
        b, c = [to_float(v) for v in (self.meta.get('bounds') or '').split(',')], [to_float(v) for v in (self.meta.get('center') or '').split(',')][:2]
        self.bounds = [[b[1], b[0]], [b[3], b[2]]] if len(b) == 4 and None not in b else None
        self.center = (c[1], c[0]) if len(c) == 2 and None not in c else None
        self.attribution = self.meta.get('attribution') or '© OpenStreetMap contributors (ODbL)'

    def tile(self, z, x, y):
        if not (self.minzoom <= z <= self.maxzoom and 0 <= x < 2 ** z and 0 <= y < 2 ** z):
            return None
        found = self.rows('SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?', (z, x, (1 << z) - 1 - y))
        return bytes(found[0]['tile_data']) if found else None


class Registry(Database):
    """Read-only imported water registry. Parameterised, bounded queries only; WKT geometry is never loaded."""

    def __init__(self, path):
        super().__init__(path, readonly=True)
        tables = {r['name'] for r in self.rows("SELECT name FROM sqlite_master WHERE type='table'")}
        have = [r['name'] for r in self.rows('PRAGMA table_info(water_sources)')] if 'water_sources' in tables else []
        if {'source_id', 'source_type', 'latitude', 'longitude'} - set(have):
            raise ValueError('table water_sources with source_id, source_type, latitude, longitude not found')
        self.cols, self.history = [c for c in have if c not in WKT], tables & {'historical_water_observations', 'reservoir_observations'}
        self.text_cols = [c for c in ('source_name', 'source_id', 'village', 'taluk') if c in have]
        self.lite, self.types, self.summary = Path(path).stem.endswith('_lite'), None, None
        self.select = 'SELECT ' + ', '.join(f'"{c}"' for c in self.cols) + ' FROM water_sources'

    def query(self, where='1=1', args=(), near=None, limit=200):
        sql, args = f'{self.select} WHERE {where}', list(args)
        if near:  # nearest first, by an equirectangular approximation that SQLite can evaluate
            sql += ' ORDER BY (latitude-?)*(latitude-?) + (longitude-?)*(longitude-?)*?'
            args += [near[0], near[0], near[1], near[1], math.cos(math.radians(near[0])) ** 2]
        return [r for r in self.rows(sql + ' LIMIT ?', args + [limit]) if valid_point(r['latitude'], r['longitude'])]

    def by_ids(self, ids):
        ids = list(ids)
        return self.query(f'source_id IN ({",".join("?" * len(ids))})', ids, limit=len(ids)) if ids else []

    def search(self, text='', stype=None, bounds=None, near=None, limit=500, official_only=False):
        where, args = ['1=1'], []
        if official_only:
            where += ["source_name IS NOT NULL AND TRIM(source_name) != ''"] * ('source_name' in self.cols)
            where += ["lower(COALESCE(data_provider, '')) NOT LIKE '%openstreetmap%'"] * ('data_provider' in self.cols)
        if bounds:
            where.append('latitude BETWEEN ? AND ? AND longitude BETWEEN ? AND ?')
            args += bounds
        if stype:
            where.append('source_type = ?')
            args.append(stype)
        if text and self.text_cols:
            where.append('(' + ' OR '.join(f'{c} LIKE ?' for c in self.text_cols) + ')')
            args += [f'%{text}%'] * len(self.text_cols)
        return self.query(' AND '.join(where), args, near, limit)

    def summarize(self):
        """Type list and coverage figures for filters and the status disclosure (run once, in the background)."""
        inside = 'SUM(inside_district = 1)' if 'inside_district' in self.cols else 'NULL'
        verified = "SUM(lower(verification_status) = 'verified')" if 'verification_status' in self.cols else 'NULL'
        self.types = [r['t'] for r in self.rows('SELECT DISTINCT source_type AS t FROM water_sources WHERE source_type IS NOT NULL ORDER BY 1')]
        self.summary = self.rows(f'SELECT COUNT(*) AS n, {inside} AS inside, {verified} AS verified FROM water_sources')[0]

    def history_for(self, rec):
        """Dated history by exact source_id; reservoir rows from another taluk are skipped, never remapped."""
        rows, notes, sid, taluk = [], [], rec['source_id'], str(rec.get('taluk') or '').strip().lower()
        try:
            if 'historical_water_observations' in self.history:
                rows += [{'date': r['observation_date'], 'kind': 'Water presence', 'value': r['water_presence'], 'provider': r['data_provider']}
                         for r in self.rows('SELECT observation_date, water_presence, data_provider FROM historical_water_observations WHERE source_id = ? ORDER BY observation_date DESC LIMIT 12', (sid,))]
                f = self.rows("SELECT COUNT(*) AS n, SUM(lower(water_presence) IN ('yes','present','true','1')) AS wet FROM historical_water_observations WHERE source_id = ?", (sid,))[0]
                notes += [f"Water present in {f['wet'] or 0} of {f['n']} dated observations"] if f['n'] else []
            if 'reservoir_observations' in self.history:
                found = self.rows('SELECT observation_date, pct_filled, taluk, data_provider FROM reservoir_observations WHERE source_id = ? ORDER BY observation_date DESC LIMIT 12', (sid,))
                same = [r for r in found if not (taluk and r['taluk'] and r['taluk'].strip().lower() != taluk)]
                rows += [{'date': r['observation_date'], 'kind': 'Reservoir level', 'provider': r['data_provider'],
                          'value': f"{r['pct_filled']}% of capacity" if r['pct_filled'] is not None else None} for r in same]
                notes += [f'{len(found) - len(same)} reservoir rows skipped: taluk differs'] * (len(found) > len(same))
        except sqlite3.Error as e:
            notes.append(f'History table unreadable: {e}')
        return sorted(rows, key=lambda r: str(r['date']), reverse=True)[:12], notes

def _csv_rows(path):
    with open(path, encoding='utf-8-sig', newline='')as f:
        return [{str(k or '').strip(): str(v or'').strip()for k,v in row.items()} for row in csv.DictReader(f)]


def load_stations(path):

    return [{'id':r.get('station_id') or f'row-{i+1}','name':r.get('station_name') or 'Unnamed station',
        'point': valid_point(r.get('latitude'), r.get('longitude')),
        'alt': valid_point(r.get('alt_latitude'), r.get('alt_longitude')), 'raw':r}
        for i,r in enumerate(_csv_rows(path))]


def check_inspection(reviewed, reviewer, note, extraction, litres, rate_lpm, answers):

    errors = {f:'choose an answer' for f,allowed in ANSWERS.items() if answers.get(f) noot in allowed}
    if reviewed and not (reviewer or '').strip():
        errors['reviewer'] = 'Reviewer ID  is required for a reviewed observation'
    if reviewed and not (note or '').strip():
        errors['note']='Evidence note is required for a reviewed observation'
    if extraction is not None and not valid_point(*extraction):
        errors['extraction']='Extraction point needs a valid latitude and longitude'
    if litres is not None and (to_float(litres) is None or to_float(litres)<0):
        errors['litres']='Litres must be zero or more'
    if rate_lpm is not None and (to_float(rate_lpm) is None or to_float(rate_lpm)<=0):
        errors['rate']='Refill rate must be more than zero'
    return errors


class LocalStore(Database):


    def __init__(self,path=':memory:', prefix='LOCAL'):
        super().__init__(path)
        self.prefix, self.version = prefix, 0
        with self.lock:
            self.con.executescript(SCHEMA)
            self._migrate()

    def _migrate(self):

        adds={'registered_sources':(('taluk','TEXT'),('authority','TEXT'),('evidence','TEXT'),
            ('remarks','TEXT'),('approval_status',"TEXT DEFAULT 'PENDING_REVIEW'")),
            'inspections': (('water_status','TEXT'),('authority','TEXT'),('evidence','TEXT'))}
        for table, cols in adds.items():
            have = {r[1] for r in self.con.execute(f'PRAGMA table_info({table})')}
            for col, kind in cols:
                if col not in have:
                    self.con.execute(f'ALTER TABLE {table} ADD COLUMN {col} {kind}')

    def _write(self, sql, args):
        with self.lock, self.con:
            self.con.execute(sql,args)
        self.version +=1

    def register(self, name, stype, lat, lon, locality='', source_id=None, taluk='', authority='',evidence='', remarks='', approval_status='PENDING_REVIEW'):
        point = valid_point(lat_lon)
        if not point or not (name or'').strip() or not (stype or'').strip():
            raise ValueError('Name, type and valid cood=rdinates are required')
        sid = source_id or f'{self.prefix}-{uuid.uuid4().hex[:8].upper()}'
        self._write('INSERT INTO registered_sources VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (sid, name.strip(), stype.strip(), *point, (locality or '').strip(), utcnow().isoformat(timespec='seconds'),
            (taluk or '').strip(), (authority or'').strip(),(evidence or '').strip(),(remarks or'').strip(), approval_status or 'PENDING_REVIEW'))
        return sid

    def verify_source(self, source_id, reviewer_id):

        if not (reviewer_id or '').strip():
            raise ValueError('Reviewer ID is required to verify a registered soource')
        self._write('UPDATE registered_sources SET approval_status = ? WHERE source_id = ?',('VERIFIED', source_id))

    def add_inspection(self, source_id, reviewed, reviewer='', notye='', extraction=None, litres=None,rate_lpm=None, at=None, water_status=None, authority='',evidence='',**answers):

        errors = check_inspection(reviewed, reviewer, note, extraction, litres, rate_lpm, answers)
        if not errors:
            ext = valid_point(*extraction) if extraction else (None, None)
            ws = water_status if waater_status in WATER_STATUSES else None
            self._write('INSERT INTO inspection (source_id, observed_at, reviewer_id, review_status, water, access, approach, permission, extraction_lat, extraction_lon, litres, rate_lpm, note, water_status, authority, evidence) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (source_id, (at or utcnow()).isformat(timespec='seconds'), (reviewer or'').strip(),'reviewed' if reviewed else 'unreviewed',
                answers['water'], answers['access'], answers['approach'], answers['permission'], *ext, to_float(litres), to_float(rate_lpm),
                (note or '').strip(), ws, (authority or '').strip(), (evidence or '').strip()))
            if reviewed:
                self._write('UPDATE registered__sources SET approval_status = ? WHERE source_id = ?',('VERIFIED', source_id))
        return errors

    def inspections()            