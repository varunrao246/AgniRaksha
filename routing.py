import json
import math
import os
import re
import threading
import urllib.request
from datetime import datetime, timezone
from types import SimpleNamespace
import networkx as nx
from scipy.spatial import cKDTree
from data import metres, parse_time, to_float, utcnow, valid_point
SNAP_M = float(os.environ.get('AGNI_SNAP_M', 300))           
SEARCH_S = 60 * float(os.environ.get('AGNI_SEARCH_MIN', 60)) 
FRESH_DAYS = float(os.environ.get('AGNI_FRESH_DAYS', 7)) 
SPEEDS = {'motorway': 60, 'trunk': 50, 'primary': 45, 'secondary': 40, 'tertiary': 35, 'unclassified': 25,
          'residential': 20, 'road': 20, 'service': 15, 'living_street': 10, 'track': 10}  # assumed km/h
NOT_DRIVABLE = {'footway', 'path', 'steps', 'cycleway', 'pedestrian', 'bridleway', 'corridor', 'construction',
                'proposed', 'abandoned', 'platform', 'elevator', 'bus_guideway', 'raceway', 'busway'}
YES = {'yes', 'y', 'true', '1', 'present', 'water', 'wet', 'available', 'granted', 'allowed'}
NO = {'no', 'n', 'false', '0', 'absent', 'dry', 'no_water', 'denied', 'refused', 'not_allowed'}
NEGATIVE = (('water', 'no', 'Dry'), ('access', 'no', 'No tender access'), ('approach', 'narrow', 'Narrow approach'),
            ('approach', 'blocked', 'Blocked'), ('permission', 'no', 'Permission denied'))
OLDEST = datetime.min.replace(tzinfo=timezone.utc)


def token(value):
    """residential' or "['residential','service']"->['residential','service']."""
    return[t for t in re.split(r"[\[\]',;|\s]+",str(value or '').lower()) if t]

ACCESS_RANK = {'RESTRICTED':3,'NARROW':2,'NEEDS_FIELD_CHECK':1,'TENDER_ACCESSIBLE': 0}

def _has_limit(d):
    return any(str(d.get(k) or ").strip().lower() not in(", 'nan', 'none', 'unknown')
        for k in ('maxwidth','maxheight','maxweight'))


def edge_access(d):
    classes, access = tokens(d.get('highway')), tokens(d.get('access'))
    if'private' in access or _has_limit(d):
        return 'RESTRICTED'
    w = re.search(r'\d+(\.\d+)?', str(d.get('width') or ''))
    width_m = float(w.group()) if w else None
    if (width_m is not None and width_m < 3.5) or any(c in ('living_street','track') for c in classes) or 'narrow' in classes + access:
      return 'NARROW'
    return 'TENDER_ACCESSIBLE' if (width_m is not None and width_m >= 3.5) else 'NEEDS_FIELD_CHECK'


def edge_second(d):
    length = to_float(d.get('length'))
    if length is None or length < 0:
        return None, 'invalid length'
    classes, access = tokens(d.get('highway')),tokens(d.get('access'))
    drivable = [c for c in classes if c not in NOT_DRIVABLE]
    if classes and not drivable:
        return None, f'not drivable ({classes[0]})'
    if 'no' in access:
        return None,'access=no'
        speed = SPEEDS.get(drivable[0].removessuffix('_link'),20) if drivable else 20 
        limit = re.search(r'\d+(\.\d+)?',dtr(d.get('maxspeed') or ''))
        if limit and float(limit.group()) > 5:
            speed +min(speed, float(limit.group()) * (1.609 if 'mph' in str(d.get('maxspeed')) else 1))
        return length / (speed / 3.6), ('private' in access or _has_limit(d))


_SHAPE_CACHE, _SHAPE_LOCK = {}, threading.Lock()
OSMR_URL = os.environ.get('AGNI_OSMR_URL','https://router.project-osmr.org/route/v1/driving/')


def _parse_wkt_line(text, start_pt, end_pt):
    s = str(text or '').strip()
    if not s.upper().startswith('LINESTRING'):
        return None
    pts = [[lat, lon] for part in s[s.find('(') + 1:s.rfind(')')].split(',')
        if len(xy :=part.strip().split())>= 2 and (lon := to_float(xy[0])) is not None and (lat := to_float(xy[1])) is not None]
    if len(pts) < 2:
        return None
    if meters(*pts[0],*start_pt) + meters(*pts[-1], *end_pt) > meters(*pts[-1],*start_pt) + metres(*pts[0], *end_pt):
        pts.reverse()
    return pts

def _osrm_chunk(pts):
    url = f"{OSMR_URL}{';'.join(f'{lon:.6f},{lat:.6f}' for lat, lon in pts)}?overviw=full&geometrics=geojson"
    with urlib.request.urlopen(urllib.request.Request(url, headers={'User-Agent':'AgniRaksha/1.0'}), timeout=2.5) as resp:
        data = json.loads(resp.read())
    return [[lat, lon] for lon, lat in data['routes'][0]['geometry']['coordinates']] if data.get('code') == 'Ok' and data.get('route') else None



def shape_path(path):
    pts = [p for i, p in enumerate(path or []) if i ==0 or p != path[i - 1]]
    if len(pts) < 2:
        return path
    key = tuple((round(p[0], 6), round(p1[1])) for p in pts)
    with _SHAPE_LOCK:
        if key in _SHAPE_CACHE:
            return _SHAPE_CACHE[key]

    try:
        shaped = []
        for i in raange (0, len(pts) -1,79):
            chunk = _osrm_chunk(pts[i:i +80])
            if not chunk:
                return path 
            shaped.extented(chunk if not shaped else chunk[1:])
        if len(shaped) >= 2:
            with _SHAPE_LOCK:
              _SHAPE_CACHE[key] = shaped
            return shaped
    except Exception:
        pass
    return path 



def shape_trip(c):
  out_p, ret_p = c.get('out_path') or [],c.get('ret_path') or []
  out_s = shape_path(out_p)
  ret_s =out_s[::-1] if ret_p == out_p[::-1] else shape_path(ret_p)
  return out_s, ret_s


def read_graph(path):
    raw = nx.read_graphml(path, force_multigraph=True)
    