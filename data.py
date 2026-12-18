import csv
import math
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone import csv
import math
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

DATA_DIR=Path(os.environ.get('AGNI_DATA_DIR') or Path(__file__).resolve().parent/'data')
FILES={'tiles':('belagavi_offline_map.mbtiles',),'graph':('belagavi_roads.graphml',),
    'water':('agni_raksha_water.sqlite','agni_raksha_water_lite.sqlite'),
    'stations':('fire_stations.csv','fire_stations(1).csv','fire_stations (1).csv')}
SURFACE_TYPES=('lake_or_pond','reservoir','tank','stream','canal','river','pond','water_body','lake',
    'pond_or_tank','storage_tank','farm_pond','water_tower','check_dam','water_works',
    'public_water_supply','pumping_station','dam_barrage')
WKT={'geometry','access_geometry','extraction_geometry'}
ANSWERS={'water':('yes','no','unknown'), 'access':('yes','no','unknown'),
    'approach':('none','narrow','blocked','unknown'),'permission':('yes','no','unknown')}
WATER_STATUSES=('FULL','LOW','DRY')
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
'''


def utcnow():
    return datetime.now(timezone.utc)


def to_float(value):
    """Parsing a number"""
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def valid_point(lat, lon):
    #check whether the latitude and longitude are valid
    lat, lon = to_float(lat), to_float(lon)
    ok = lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0, 0)
    return (lat, lon) if ok else None


def parse_time(text):
    try:
        moment = datetime.fromisoformat(str(text).strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def metres(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 12742000 * math.asin(math.sqrt(max(0, min(1, a))))


class Database:

    def __init__(self, path, readonly=False):
        target = f'{Path(path).resolve().as_uri()}?mode=ro' if readonly else str(path)
        self.con = sqlite3.connect(target, uri=readonly, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.lock = threading.Lock()

    def rows(self, sql, args=()):
        with self.lock:
            return [dict(row) for row in self.con.execute(sql, list(args))]


class TileStore(Database):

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
        if near:  # takes nearest first
            sql += ' ORDER BY (latitude-?)*(latitude-?) + (longitude-?)*(longitude-?)*?'
            args += [near[0], near[0], near[1], near[1], math.cos(math.radians(near[0])) ** 2]
        records = []
        for r in self.rows(sql + ' LIMIT ?', args + [limit]):
            if pt := valid_point(r['latitude'], r['longitude']):
                r['latitude'], r['longitude'] = pt
                records.append(r)
        return records

    def by_ids(self, ids):
        ids = list(ids)
        return self.query(f'source_id IN ({",".join("?" * len(ids))})', ids, limit=len(ids)) if ids else []

    def search(self, text='', stype=None, bounds=None, near=None, limit=500, official_only=False):
        where, args = ['1=1'], []
        if official_only:
            where += ["source_name IS NOT NULL AND TRIM(source_name) != '' AND lower(TRIM(source_name)) NOT LIKE 'unnamed%'"] * ('source_name' in self.cols)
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
        inside = 'SUM(inside_district = 1)' if 'inside_district' in self.cols else 'NULL'
        verified = "SUM(lower(verification_status) = 'verified')" if 'verification_status' in self.cols else 'NULL'
        self.types = [r['t'] for r in self.rows('SELECT DISTINCT source_type AS t FROM water_sources WHERE source_type IS NOT NULL ORDER BY 1')]
        self.summary = self.rows(f'SELECT COUNT(*) AS n, {inside} AS inside, {verified} AS verified FROM water_sources')[0]

    def history_for(self, rec):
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

    errors = {f:'Choose an answer' for f,allowed in ANSWERS.items() if answers.get(f) not in allowed}
    if reviewed and not (reviewer or '').strip():
        errors['reviewer'] = 'Reviewer ID is required for a reviewed observation'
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
        point = valid_point(lat,lon)
        if not point or not (name or'').strip() or not (stype or'').strip():
            raise ValueError('Name, type and valid coordinates are required')
        sid = source_id or f'{self.prefix}-{uuid.uuid4().hex[:8].upper()}'
        self._write('INSERT INTO registered_sources (source_id,source_name,source_type,latitude,longitude,locality,created_at,taluk,authority,evidence,remarks,approval_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (sid, name.strip(), stype.strip(), *point, (locality or '').strip(), utcnow().isoformat(timespec='seconds'),
            (taluk or '').strip(), (authority or'').strip(),(evidence or '').strip(),(remarks or'').strip(), approval_status or 'PENDING_REVIEW'))
        return sid

    def verify_source(self, source_id, reviewer_id):

        if not (reviewer_id or '').strip():
            raise ValueError('Reviewer ID is required to verify a registered source')
        self._write('UPDATE registered_sources SET approval_status = ? WHERE source_id = ?',('VERIFIED', source_id))

    def add_inspection(self, source_id, reviewed, reviewer='', note='', extraction=None, litres=None,rate_lpm=None, at=None, water_status=None, authority='',evidence='',**answers):

        errors = check_inspection(reviewed, reviewer, note, extraction, litres, rate_lpm, answers)
        if not errors:
            ext = valid_point(*extraction) if extraction else (None, None)
            ws = water_status if water_status in WATER_STATUSES else None
            self._write('INSERT INTO inspections (source_id, observed_at, reviewer_id, review_status, water, access, approach, permission, extraction_lat, extraction_lon, litres, rate_lpm, note, water_status, authority, evidence) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (source_id, (at or utcnow()).isoformat(timespec='seconds'), (reviewer or'').strip(),'reviewed' if reviewed else 'unreviewed',
                answers['water'], answers['access'], answers['approach'], answers['permission'], *ext, to_float(litres), to_float(rate_lpm),
                (note or '').strip(), ws, (authority or '').strip(), (evidence or '').strip()))
            if reviewed:
                self._write('UPDATE registered_sources SET approval_status = ? WHERE source_id = ?',('VERIFIED', source_id))
        return errors

    def inspections(self, ids):

        ids, found = list(ids), {}
        for row in self.rows(f'SELECT * FROM inspections WHERE source_id IN ({",".join("?" * len(ids))}) ORDER BY observed_at DESC, inspection_id DESC', ids) if ids else[]:
            found.setdefault(row['source_id'],[]).append(row)
        return found
    
    def inspected_ids(self, reviewed_only=False):
        where = " WHERE review_status = 'reviewed'" if reviewed_only else ''
        return [r['source_id'] for r in self.rows('SELECT DISTINCT source_id FROM inspections' + where)]

    def registered(self,where='1=1',args=()):
        return [{'source_id': r['source_id'],'source_name': r['source_name'], 'source_type':r['source_type'],
            'latitude': r['latitude'], 'longitude':r['longitude'],'village':r['locality'],'local':True,
            'taluk': r.get('taluk'), 'authority': r.get('authority'), 'evidence': r.get('evidence'),'remarks':r.get('remarks'),'approval_status': r.get('approval_status') or 'PENDING_REVIEW',
            'data_provider': r.get('authority') or 'Local registration','acquisition_date': r['created_at']}
            for r in self.rows(f'SELECT* FROM registered_sources WHERE {where}',args) if valid_point(r['latitude'], r['longitude'])]

    def counts(self):

        reg = self.rows("SELECT COUNT(*) AS n,SUM(approval_status = 'PENDING_REVIEW') AS pending, SUM(source_id LIKE'NRSD-%') AS nrsd FROM registered_sources")[0]
        rev = self.rows("SELECT COUNT(DISTINCT source_id) AS n, MAX(observed_at) AS last_at FROM inspections WHERE review_status = 'reviewed'")[0]
        proj = self.rows('SELECT COUNT(*) AS n FROM lake_projects')[0]['n']
        return {'registered': reg['n'] or 0, 'pending':reg['pending'] or 0, 'nrsd':reg['nrsd'] or 0,
            'projects': proj or 0,'reviewed': rev['n'] or 0, 'last_update': rev['last_at']}

    def import_official_assets(self,path):

        imported=0
        with self.lock, self.con:
            for r in _csv_rows(path):
                pt, sid, name, stype = valid_point(r.get('latitude'),r.get('longitude')),r.get('asset_id'), r.get('asset_name_as_published'), r.get('asset_type')
                if not (pt and sid and name and stype):
                    continue
                ev = '|'.join(v for v in (r.get('source_title'), r.get('source_version'),r.get('source_url')) if v)
                rem = f"Published storage capacity (not current water): {r.get('live_storage_capacity_mcm') or 'unknown'} MCM; Basin: {r.get('river_basin') or 'unknown'}."
                govt_dt = '2025-04-01' if 'april 2025' in (r.get('source_version') or '').lower() else ''
                imported += self.con.execute(
                    'INSERT OR IGNORE INTO registered_sources (source_id,source_name,source_type,latitude,longitude,locality,created_at,taluk,authority,evidence,remarks,approval_status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                    (sid, name, stype.lower().replace(' ','_'), *pt, r.get('river_or_nala') or '', govt_dt,
                    r.get('district_as_published') or 'Belagavi', r.get('owner_as_published') or '', ev, rem, 'PENDING_REVIEW')).rowcount
        self.version += bool(imported)
        return imported

    def import_lake_projects(self,path):

        imported=0
        with self.lock, self.con:
            for r in _csv_rows(path):
                name, ulb = r.get('waterbody_project_name'), r.get('urban_local_body')
                if not (name and ulb):
                    continue
                pt = valid_point(r.get('latitude'), r.get('longitude')) or (None,None)
                imported += self.con.execute(
                    'INSERT OR IGNORE INTO lake_projects VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                    (name, ulb, r.get('project_type') or '', to_float(r.get('estimated_cost_crore_inr')),
                    r.get('official_project_milestone') or '',r.get('source_title') or '',
                    r.get('source_date_or_access_date') or '',*pt,
                    r.get('firefighting_operational_status') or 'NOT_VERIFIED_FOR_FIREFIGHTING',
                    r.get('operational_note') or'')).rowcount
        return imported

    def lake_projects(self):
        return self.rows('SELECT * FROM lake_projects ORDER BY project_name')


class Sources:


    def __init__(self, registry, store):
        self.registry, self.store = registry,store

    def _attach(self, records):
        found = self.store.inspections([r['source_id'] for r in records]) if self.store else{}
        for r in records:
            r['insps'] = found.get(r['source_id'],[])
        return records

    def nearby(self, lat, lon, radii=(2, 5, 10, 25), want=5, cap=60):
        # Search the full bounded area; closer unverified sites must not hide reviewed alternatives.
        km = max(radii)
        local_regs = self.store.registered() if self.store else []
        ids = self.store.inspected_ids() if self.store else []
        inspected = self.registry.by_ids(ids) if self.registry else []
        rows = []
        if self.registry:
            dlat, dlon = km / 111.0, km / (111.0 * max(0.1, math.cos(math.radians(lat))))
            rows = self.registry.search(bounds=(lat-dlat, lat+dlat, lon-dlon, lon+dlon),
                                        near=(lat, lon), limit=cap, official_only=True)
        distance = lambda r: metres(lat, lon, r['latitude'], r['longitude'])
        named = lambda r: str(r.get('source_name') or '').strip() and not str(r.get('source_name') or '').lower().startswith('unnamed')
        recs = {r['source_id']: r for r in local_regs + rows + inspected
                if named(r) and distance(r) <= km * 1000}
        ordered = sorted(recs.values(), key=distance)
        priority = [r for r in ordered if r['source_id'] in set(ids)]
        near = list({r['source_id']: r for r in priority + ordered[:cap]}.values())
        return self._attach(near), {'km': km, 'count': len(near), 'capped': len(rows) >= cap or len(ordered) > cap}

    def search(self,text='',stype=None, bounds=None, near=None, limit=500, operational_only=True):

        words, (south, north, west, east) = text.lower(), bounds or (-90, 90, -180, 180)
        rows = [] if operational_only or not self.registry else self.registry.search(text,stype, bounds, near, limit, official_only =True)
        ids = set(self.store.inspected_ids(reviewed_only=True)) if operational_only and self.store else set()
        extra = [r for r in (self.store.registered() if self.store else []) if not operational_only or r['source_id'] in ids]
        if operational_only and self.registry:
            extra += self.registry.by_ids(ids)
        for r in extra:
            if south <= r['latitude'] <= north and west <= r['longitude'] <= east and stype in(None, r['source_type']) and words in f"{r.get('source_name','')} {r['source_id']} {r.get('village','')}".lower():
                rows.append(r)
        seen, deduped = set(),[]
        for r in rows:
            if not r.get('source_name') or str(r['source_name']).lower().startswith('unnamed'):
                continue
            key=(str(r.get('source_name') or r['source_id']).strip().lower(), round(r['latitude'], 4), round(r['longitude'],4))
            if key not in seen:
                seen.add(key)
                deduped.append(r)
        if near:
            deduped.sort(key=lambda r: metres(near[0], near[1], r['latitude'], r['longitude']))
        return self._attach(deduped[:limit])

    def get(self,sid):
        rows = self.registry.by_ids([sid]) if self.registry else []
        rows = rows or (self.store.registered('source_id = ?', (sid,)) if self.store else [])
        return self._attach(rows)[0] if rows else None


def open_resources(data_dir=None):

    folder = Path(data_dir or DATA_DIR)
    if not folder.exists() and folder == Path(__file__).resolve().parent/'data':
        folder.mkdir()
    res= SimpleNamespace(dir=folder, tiles=None, registry = None, stations=[], store=None, graph_path= None,
            problems=[] if folder .is_dir() else[f'Data folder not found: {folder}'])
    for key, attr, label, opener in (('tiles', 'tiles', 'offline basemap', TileStore), ('water', 'registry', 'water registry', Registry),
            ('stations', 'stations', 'fire stations', load_stations), ('graph','graph_path','road graph', Path)):
        path = next((folder / name for name in FILES[key] if (folder/name).is_file()), None)
        if not path:
            res.problems.append(f'Missing {FILES[key][0]}({label})')
            continue
        try:
                setattr(res, attr, opener(path))
        except (OSError, sqlite3.Error, ValueError, csv.Error, UnicodeError) as e:
                res.problems.append(f'{path.name}: {e}')
    if res.registry and res.registry.lite:
            res.problems.append('Lite registry in use: history tables '+ (','.join(sorted(res.registry.history)) or 'absent'))
    local = Path(os.environ.get('AGNI_LOCAL_DB') or folder / 'agni_raksha_local.sqlite')
    try:
            res.store=LocalStore(local)
            for fname, fn in (('belagavi_official_water_assets_nrsd_2025.csv', res.store.import_official_assets),
                ('belagavi_official_lake_projects.csv', res.store.import_lake_projects)):
                if (folder/fname).is_file():
                    fn(folder/fname)
    except (OSError, sqlite3.Error, csv.Error, ValueError) as e:
            res.problems.append(f'Local store {local} not writable ({e}); observations cannot be saved')
    return res

            
from pathlib import Path
from types import SimpleNamespace

DATA_DIR=Path(os.environ.get('AGNI_DATA_DIR') or Path(__file__).resolve().parent/'data')
FILES={'tiles':('belagavi_offline_map.mbtiles',),'graph':('belagavi_roads.graphml',),
    'water':('agni_raksha_water.sqlite','agni_raksha_water_lite.sqlite'),
    'stations':('fire_stations.csv','fire_stations(1).csv','fire_stations (1).csv')}
SURFACE_TYPES=('lake_or_pond','reservoir','tank','stream','canal','river','pond','water_body','lake',
    'pond_or_tank','storage_tank','farm_pond','water_tower','check_dam','water_works')
WKT={'geometry','access_geometry','extraction_geometry'}
ANSWERS={'water':('yes','no','unknown'), 'access':('yes','no','unknown'),
    'approach':('none','narrow','blocked','unknown'),'permission':('yes','no','unknown')}
WATER_STATUSES=('FULL','LOW','DRY')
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
'''


def utcnow():
    return datetime.now(timezone.utc)


def to_float(value):
    """Parsing a number"""
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def valid_point(lat, lon):
    #check whether the latitude and longitude are valid
    lat, lon = to_float(lat), to_float(lon)
    ok = lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0, 0)
    return (lat, lon) if ok else None


def parse_time(text):
    try:
        moment = datetime.fromisoformat(str(text).strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def metres(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 12742000 * math.asin(math.sqrt(a))


class Database:

    def __init__(self, path, readonly=False):
        target = f'{Path(path).resolve().as_uri()}?mode=ro' if readonly else str(path)
        self.con = sqlite3.connect(target, uri=readonly, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.lock = threading.Lock()

    def rows(self, sql, args=()):
        with self.lock:
            return [dict(row) for row in self.con.execute(sql, list(args))]


class TileStore(Database):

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
        if near:  # takes nearest first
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
        inside = 'SUM(inside_district = 1)' if 'inside_district' in self.cols else 'NULL'
        verified = "SUM(lower(verification_status) = 'verified')" if 'verification_status' in self.cols else 'NULL'
        self.types = [r['t'] for r in self.rows('SELECT DISTINCT source_type AS t FROM water_sources WHERE source_type IS NOT NULL ORDER BY 1')]
        self.summary = self.rows(f'SELECT COUNT(*) AS n, {inside} AS inside, {verified} AS verified FROM water_sources')[0]

    def history_for(self, rec):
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

    errors = {f:'Choose an answer' for f,allowed in ANSWERS.items() if answers.get(f) not in allowed}
    if reviewed and not (reviewer or '').strip():
        errors['reviewer'] = 'Reviewer ID is required for a reviewed observation'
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
        point = valid_point(lat,lon)
        if not point or not (name or'').strip() or not (stype or'').strip():
            raise ValueError('Name, type and valid coordinates are required')
        sid = source_id or f'{self.prefix}-{uuid.uuid4().hex[:8].upper()}'
        self._write('INSERT INTO registered_sources VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (sid, name.strip(), stype.strip(), *point, (locality or '').strip(), utcnow().isoformat(timespec='seconds'),
            (taluk or '').strip(), (authority or'').strip(),(evidence or '').strip(),(remarks or'').strip(), approval_status or 'PENDING_REVIEW'))
        return sid

    def verify_source(self, source_id, reviewer_id):

        if not (reviewer_id or '').strip():
            raise ValueError('Reviewer ID is required to verify a registered source')
        self._write('UPDATE registered_sources SET approval_status = ? WHERE source_id = ?',('VERIFIED', source_id))

    def add_inspection(self, source_id, reviewed, reviewer='', note='', extraction=None, litres=None,rate_lpm=None, at=None, water_status=None, authority='',evidence='',**answers):

        errors = check_inspection(reviewed, reviewer, note, extraction, litres, rate_lpm, answers)
        if not errors:
            ext = valid_point(*extraction) if extraction else (None, None)
            ws = water_status if water_status in WATER_STATUSES else None
            self._write('INSERT INTO inspections (source_id, observed_at, reviewer_id, review_status, water, access, approach, permission, extraction_lat, extraction_lon, litres, rate_lpm, note, water_status, authority, evidence) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (source_id, (at or utcnow()).isoformat(timespec='seconds'), (reviewer or'').strip(),'reviewed' if reviewed else 'unreviewed',
                answers['water'], answers['access'], answers['approach'], answers['permission'], *ext, to_float(litres), to_float(rate_lpm),
                (note or '').strip(), ws, (authority or '').strip(), (evidence or '').strip()))
            if reviewed:
                self._write('UPDATE registered_sources SET approval_status = ? WHERE source_id = ?',('VERIFIED', source_id))
        return errors

    def inspections(self, ids):

        ids, found = list(ids), {}
        for row in self.rows(f'SELECT * FROM inspections WHERE source_id IN ({",".join("?" * len(ids))}) ORDER BY observed_at DESC, inspection_id DESC', ids) if ids else[]:
            found.setdefault(row['source_id'],[]).append(row)
        return found
    
    def inspected_ids(self):
        return [r['source_id'] for r in self.rows('SELECT DISTINCT source_id FROM inspections')]

    def registered(self,where='1=1',args=()):
        return [{'source_id': r['source_id'],'source_name': r['source_name'], 'source_type':r['source_type'],
            'latitude': r['latitude'], 'longitude':r['longitude'],'village':r['locality'],'local':True,
            'taluk': r.get('taluk'), 'authority': r.get('authority'), 'evidence': r.get('evidence'),'remarks':r.get('remarks'),'approval_status': r.get('approval_status') or 'PENDING_REVIEW',
            'data_provider': r.get('authority') or 'Local registration','acquisition_date': r['created_at']}
            for r in self.rows(f'SELECT* FROM registered_sources WHERE {where}',args)]

    def counts(self):

        reg = self.rows("SELECT COUNT(*) AS n,SUM(approval_status = 'PENDING_REVIEW') AS pending, SUM(source_id LIKE'NRSD-%') AS nrsd FROM registered_sources")[0]
        rev = self.rows("SELECT COUNT(DISTINCT source_id) AS n, MAX(observed_at) AS last_at FROM inspections WHERE review_status = 'reviewed'")[0]
        proj = self.rows('SELECT COUNT(*) AS n FROM lake_projects')[0]['n']
        return {'registered': reg['n'] or 0, 'pending':reg['pending'] or 0, 'nrsd':reg['nrsd'] or 0,
            'projects': proj or 0,'reviewed': rev['n'] or 0, 'last_update': rev['last_at']}

    def import_official_assets(self,path):

        imported=0
        with self.lock, self.con:
            for r in _csv_rows(path):
                pt, sid, name, stype = valid_point(r.get('latitude'),r.get('longitude')),r.get('asset_id'), r.get('asset_name_as_published'), r.get('asset_type')
                if not (pt and sid and name and stype):
                    continue
                ev = '|'.join(v for v in (r.get('source_title'), r.get('source_version'),r.get('source_url')) if v)
                live = to_float(r.get('live_storage_capacity_mcm'))
                tag = 'FULL' if (live is not None and live >=1.0) else 'LOW'
                rem = f"NRSD_STATUS={tag}; Basin:{r.get('river_basin') or 'unknown'}; Live MCM: {r.get('live_storage_capacity_mcm') or 'n/a'}."
                govt_dt = '2025-04-01' if 'april 2025' in (r.get('source_version') or '').lower() else utcnow().strftime('%Y-%m-%d')
                imported += self.con.execute(
                    'INSERT OR IGNORE INTO registered_sources VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                    (sid, name, stype.lower().replace(' ','_'), *pt, r.get('river_or_nala') or '', govt_dt,
                    r.get('district_as_published') or 'Belagavi', r.get('owner_as_published') or '', ev, rem, 'VERIFIED')).rowcount
                self.con.execute('UPDATE registered_sources SET created_at=?, remarks = ?, approval_status = ? WHERE source_id = ?',
                    (govt_dt, rem, 'VERIFIED', sid))
        self.version += bool(imported)
        return imported

    def import_lake_projects(self,path):

        imported=0
        with self.lock, self.con:
            for r in _csv_rows(path):
                name, ulb = r.get('waterbody_project_name'), r.get('urban_local_body')
                if not (name and ulb):
                    continue
                pt = valid_point(r.get('latitude'), r.get('longitude')) or (None,None)
                imported += self.con.execute(
                    'INSERT OR IGNORE INTO lake_projects VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                    (name, ulb, r.get('project_type') or '', to_float(r.get('estimated_cost_crore_inr')),
                    r.get('official_project_milestone') or '',r.get('source_title') or '',
                    r.get('source_date_or_access_date') or '',*pt,
                    r.get('firefighting_operational_status') or 'NOT_VERIFIED_FOR_FIREFIGHTING',
                    r.get('operational_note') or'')).rowcount
        return imported

    def lake_projects(self):
        return self.rows('SELECT * FROM lake_projects ORDER BY project_name')


class Sources:


    def __init__(self, registry, store):
        self.registry, self.store = registry,store

    def _attach(self, records):
        found = self.store.inspections([r['source_id'] for r in records]) if self.store else{}
        for r in records:
            r['insps'] = found.get(r['source_id'],[])
        return records

    def nearby(self, lat, lon, radii=(2,5,10,25), want=5, cap = 60):

        recs, km, rows = {}, radii[-1], []
        local_regs = self.store.registered() if self.store else[]
        insp_ids = set(self.store.inspected_ids()) if self.store else set()
        insp_recs = self.registry.by_ids(insp_ids) if (self.registry and insp_ids) else []
        for km in radii:
            recs = {r['source_id']: r for r in local_regs + insp_recs
                if metres(lat,lon,r['latitude'], r['longitude']) <=km* 1000}
            if len(recs) >= want:
                break
        if self.registry and len(recs) < want:
            where = f'latitude BETWEEN ? AND ? AND longitude BETWEEN ? AND ? AND source_type IN ({",".join("?" * len(SURFACE_TYPES))})'
            for km in radii:
                dlat, dlon = km/111.0,km/(111.0*max(0.1,math.cos(math.radians(lat))))
                rows = self.registry.query(where, [lat-dlat, lat+dlat, lon-dlon, lon+dlon, *SURFACE_TYPES], near=(lat,lon),limit=cap)
                cand = {r['source_id']: r for r in rows if metres(lat,lon,r['latitude'], r['longitude']) <= km* 1000}
                cand.update({r['source_id']: r for r in local_regs + insp_recs if metres(lat,lon,r['latitude'], r['longitude']) <=km*1000})
                recs = cand
                if len(recs) >= want:
                    break
        near = sorted(recs.values(), key=lambda r:metres(lat,lon,r['latitude'], r['longitude']))
        return self._attach(near),{'km':km, 'count': len(near), 'capped': len(rows)>=cap}

    def search(self,text='',stype=None, bounds=None, near=None, limit=500, operational_only=True):

        words, (south, north, west, east) = text.lower(), bounds or (-90, 90, -180, 180)
        rows = [] if operational_only or not self.registry else self.registry.search(text,stype, bounds, near, limit, official_only =True)
        extra = list(self.store.registered() if self.store else[]) + (self.registry.by_ids(self.store.inspected_ids()) if operational_only and self.registry and self.store else[])
        for r in extra:
            if south <= r['latitude'] <= north and west <= r['longitude'] <= east and stype in(None, r['source_type']) and words in f"{r.get('source_name','')} {r['source_id']} {r.get('village','')}".lower():
                rows.append(r)
        seen, deduped = set(),[]
        for r in rows:
            key=(str(r.get('source_name') or r['source_id']).strip().lower(), round(r['latitude'], 4), round(r['longitude'],4))
            if key not in seen:
                seen.add(key)
                deduped.append(r)
        if near:
            deduped.sort(key=lambda r: metres(near[0], near[1], r['latitude'], r['longitude']))
        return self._attach(deduped[:limit])

    def get(self,sid):
        rows = self.store.registered('source_id = ?', (sid,)) if self.store else[]
        rows = rows or (self.registry.by_ids([sid]) if self.registry else[])
        return self._attach(rows)[0] if rows else None


def open_resources(data_dir=None):

    folder = Path(data_dir or DATA_DIR)
    if not folder.exists() and folder == Path(__file__).resolve().parent/'data':
        folder.mkdir()
    res= SimpleNamespace(dir=folder, tiles=None, registry = None, stations=[], store=None, graph_path= None,
            problems=[] if folder .is_dir() else[f'Data folder not found: {folder}'])
    for key, attr, label, opener in (('tiles', 'tiles', 'offline basemap', TileStore), ('water', 'registry', 'water registry', Registry),
            ('stations', 'stations', 'fire stations', load_stations), ('graph','graph_path','road graph', Path)):
        path = next((folder / name for name in FILES[key] if (folder/name).is_file()), None)
        if not path:
            res.problems.append(f'Missing {FILES[key][0]}({label})')
            continue
        try:
                setattr(res, attr, opener(path))
        except (OSError, sqlite3.Error, ValueError, csv.Error, UnicodeError) as e:
                res.problems.append(f'{path.name}: {e}')
    if res.registry and res.registry.lite:
            res.problems.append('Lite registry in use: history tables '+ (','.join(sorted(res.registry.history)) or 'absent'))
    local = Path(os.environ.get('AGNI_LOCAL_DB') or folder / 'agni_raksha_local.sqlite')
    try:
            res.store=LocalStore(local)
            for fname, fn in (('belagavi_official_water_assets_nrsd_2025.csv', res.store.import_official_assets),
                ('belagavi_official_lake_projects.csv', res.store.import_lake_projects)):
                if (folder/fname).is_file():
                    fn(folder/fname)
    except (OSError, sqlite3.Error, csv.Error, ValueError) as e:
            res.problems.append(f'Local store {local} not writable ({e}); observations cannot be saved')
    return res

            
