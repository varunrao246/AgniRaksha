import json
import math
import os
import re
import threading
import urllib.request
from datetime import datetime, timezone
from types import SimpleNamespace"""Road graph, evidence rules, ranking and refill-trip arithmetic: plain deterministic rules, no scores.
Travel times use ASSUMED speeds per road class (capped by recorded limits). They are estimates, not measured
driving times, and a road class never confirms that a tender fits the road."""
import math
import os
import re
from datetime import datetime, timezone
from types import SimpleNamespace

import networkx as nx
from scipy.spatial import cKDTree

from data import metres, parse_time, to_float, utcnow, valid_point

SNAP_M = float(os.environ.get('AGNI_SNAP_M', 300))            # max straight gap from a point to the road graph
SEARCH_S = 60 * float(os.environ.get('AGNI_SEARCH_MIN', 60))  # bounded search, minutes of assumed travel
FRESH_DAYS = float(os.environ.get('AGNI_FRESH_DAYS', 7))       # demo policy, not a fire-service standard
SPEEDS = {'motorway': 60, 'trunk': 50, 'primary': 45, 'secondary': 40, 'tertiary': 35, 'unclassified': 25,
          'residential': 20, 'road': 20, 'service': 15, 'living_street': 10, 'track': 10}  # assumed km/h
NOT_DRIVABLE = {'footway', 'path', 'steps', 'cycleway', 'pedestrian', 'bridleway', 'corridor', 'construction',
                'proposed', 'abandoned', 'platform', 'elevator', 'bus_guideway', 'raceway', 'busway'}
YES = {'yes', 'y', 'true', '1', 'present', 'water', 'wet', 'available', 'granted', 'allowed'}
NO = {'no', 'n', 'false', '0', 'absent', 'dry', 'no_water', 'denied', 'refused', 'not_allowed'}
NEGATIVE = (('water', 'no', 'Dry'), ('access', 'no', 'No tender access'), ('approach', 'narrow', 'Narrow approach'),
            ('approach', 'blocked', 'Blocked'), ('permission', 'no', 'Permission denied'))
OLDEST = datetime.min.replace(tzinfo=timezone.utc)


def tokens(value):
    """'residential' or "['residential', 'service']" -> ['residential', 'service']."""
    return [t for t in re.split(r"[\[\]',;|\s]+", str(value or '').lower()) if t]


ACCESS_RANK = {'RESTRICTED': 3, 'NARROW': 2, 'NEEDS_FIELD_CHECK': 1, 'TENDER_ACCESSIBLE': 0}


def _has_limit(d):
    return any(str(d.get(k) or '').strip().lower() not in ('', 'nan', 'none', 'unknown')
               for k in ('maxwidth', 'maxheight', 'maxweight'))


def edge_access(d):
    """Classify road edge for fire-tender fit without inventing missing width data."""
    classes, access = tokens(d.get('highway')), tokens(d.get('access'))
    if 'private' in access or _has_limit(d):
        return 'RESTRICTED'
    w = re.search(r'\d+(\.\d+)?', str(d.get('width') or ''))
    width_m = float(w.group()) if w else None
    if (width_m is not None and width_m < 3.5) or any(c in ('living_street', 'track') for c in classes) or 'narrow' in classes + access:
        return 'NARROW'
    return 'TENDER_ACCESSIBLE' if (width_m is not None and width_m >= 3.5) else 'NEEDS_FIELD_CHECK'


def edge_seconds(d):
    """(seconds, flagged) or (None, reason). Flagged: recorded size/weight limits or private access."""
    length = to_float(d.get('length'))
    if length is None or length <= 0:
        return None, 'invalid length'
    classes, access = tokens(d.get('highway')), tokens(d.get('access'))
    drivable = [c for c in classes if c not in NOT_DRIVABLE]
    if classes and not drivable:
        return None, f'not drivable ({classes[0]})'
    if 'no' in access:
        return None, 'access=no'
    speed = SPEEDS.get(drivable[0].removesuffix('_link'), 20) if drivable else 20
    limit = re.search(r'\d+(\.\d+)?', str(d.get('maxspeed') or ''))
    if limit and float(limit.group()) > 5:
        speed = min(speed, float(limit.group()) * (1.609 if 'mph' in str(d.get('maxspeed')) else 1))
    return length / (speed / 3.6), ('private' in access or _has_limit(d))


def _parse_wkt_line(text, start_pt, end_pt):
    """Parse WKT LINESTRING (lon lat, ...) into [[lat, lon], ...] oriented start_pt -> end_pt, or None."""
    s = str(text or '').strip()
    if not s.upper().startswith('LINESTRING'):
        return None
    pts = [[lat, lon] for part in s[s.find('(') + 1:s.rfind(')')].split(',')
           if len(xy := part.strip().split()) >= 2 and (lon := to_float(xy[0])) is not None and (lat := to_float(xy[1])) is not None]
    if len(pts) < 2:
        return None
    if metres(*pts[0], *start_pt) + metres(*pts[-1], *end_pt) > metres(*pts[-1], *start_pt) + metres(*pts[0], *end_pt):
        pts.reverse()
    return pts


def shape_path(path):
    return [p for i, p in enumerate(path or []) if i == 0 or p != path[i - 1]]


def shape_trip(c):
    return shape_path(c.get('out_path')), shape_path(c.get('ret_path'))


def read_graph(path):
    """Load GraphML once (direction and parallel edges kept); keep the fastest usable edge per direction."""
    raw = nx.read_graphml(path, force_multigraph=True)
    g, dropped = nx.DiGraph(), {}
    for n, d in raw.nodes(data=True):
        point = valid_point(d.get('y'), d.get('x'))
        if point:
            g.add_node(n, lat=point[0], lon=point[1])
    for u, v, d in raw.edges(data=True):
        seconds, flag = edge_seconds(d) if u in g and v in g else (None, 'node without coordinates')
        if seconds is None:
            dropped[flag] = dropped.get(flag, 0) + 1
        elif not g.has_edge(u, v) or (ACCESS_RANK[edge_access(d)], seconds) < (ACCESS_RANK[g[u][v]['acc']], g[u][v]['t']):
            geom = _parse_wkt_line(d.get('geometry'), (g.nodes[u]['lat'], g.nodes[u]['lon']), (g.nodes[v]['lat'], g.nodes[v]['lon']))
            g.add_edge(u, v, t=seconds, m=to_float(d.get('length')), lim=flag, geom=geom, acc=edge_access(d))
    g.remove_nodes_from([n for n in list(g) if g.degree(n) == 0])
    if not g.number_of_edges():
        raise ValueError('no usable road edges')
    return g, {'nodes': raw.number_of_nodes(), 'edges': raw.number_of_edges(), 'dropped': dropped}


class RoadGraph:
    """Directed road graph with a KD-tree over node positions in a local metric projection."""

    def __init__(self, g, stats=None, toy=False):
        self.g, self.r, self.stats, self.toy, self.ids = g, g.reverse(copy=False), stats or {}, toy, list(g.nodes)
        self.drivable = nx.subgraph_view(g, filter_edge=lambda u, v: g[u][v].get('acc') not in ('NARROW', 'RESTRICTED'))
        self.back = self.drivable.reverse(copy=False)
        lats, lons = [g.nodes[n]['lat'] for n in self.ids], [g.nodes[n]['lon'] for n in self.ids]
        self.kx, self.ky = 111320 * math.cos(math.radians(sum(lats) / len(lats))), 110570
        self.tree = cKDTree([(lon * self.kx, lat * self.ky) for lat, lon in zip(lats, lons)])
        self.bounds = (min(lats), min(lons), max(lats), max(lons))

    def pos(self, n): return self.g.nodes[n]['lat'], self.g.nodes[n]['lon']
    def snap(self, lat, lon): return self.ids[(q := self.tree.query((lon * self.kx, lat * self.ky)))[1]], float(q[0])

    def search(self, node, cutoff=SEARCH_S):
        """Bounded Dijkstra from one node: outward on the graph, and back via the reversed graph."""
        # Known restricted edges cannot be used; unknown widths remain explicitly uncertain.
        fp, fd = nx.dijkstra_predecessor_and_distance(self.drivable, node, cutoff=cutoff, weight='t')
        rp, rd = nx.dijkstra_predecessor_and_distance(self.back, node, cutoff=cutoff, weight='t')
        return SimpleNamespace(node=node, fp=fp, fd=fd, rp=rp, rd=rd, cutoff=cutoff)

    @staticmethod
    def walk(pred, n):
        seq = [n]
        while pred.get(seq[-1]):
            seq.append(pred[seq[-1]][0])
        return seq

    def leg(self, seq):
        """Metres, flagged-edge presence and [lat, lon] geometry of a directed node sequence."""
        pairs = list(zip(seq, seq[1:]))
        path = [list(self.pos(seq[0]))] if seq else []
        for a, b in pairs:
            geom = self.g[a][b].get('geom')
            path.extend(geom[1:] if geom else [list(self.pos(b))])
        return sum(self.g[a][b]['m'] for a, b in pairs), any(self.g[a][b]['lim'] for a, b in pairs), path

    def leg_access(self, seq):
        """Worst-case road accessibility class along a directed node sequence."""
        accs = [self.g[a][b].get('acc', 'NEEDS_FIELD_CHECK') for a, b in zip(seq, seq[1:])]
        return max(accs, key=lambda a: ACCESS_RANK.get(a, 1)) if accs else 'NEEDS_FIELD_CHECK'

    def trip(self, srch, lat, lon):
        """Outbound and return legs between the search origin and a point; (None, reason) when unroutable."""
        n, gap = self.snap(lat, lon)
        if gap > SNAP_M:
            return None, f'No reliable route (nearest road {gap:,.0f} m away)'
        if n not in srch.fd or n not in srch.rd:
            return None, f'No reliable route within {srch.cutoff / 60:.0f} min search'
        out_seq, ret_seq = self.walk(srch.fp, n)[::-1], self.walk(srch.rp, n)
        out_m, out_lim, out_path = self.leg(out_seq)
        ret_m, ret_lim, ret_path = self.leg(ret_seq)
        road_access = max((self.leg_access(out_seq), self.leg_access(ret_seq)), key=lambda a: ACCESS_RANK.get(a, 1))
        return {'gap_m': gap, 'out_s': srch.fd[n], 'ret_s': srch.rd[n], 'out_m': out_m, 'ret_m': ret_m,
                'out_path': out_path, 'ret_path': ret_path, 'limits': out_lim or ret_lim, 'road_access': road_access}, None


def imported_observation(rec):
    """Imported evidence as one observation: reviewed only if the record states a dated verification."""
    text = lambda key: str(rec.get(key) or '').strip().lower()
    answer = lambda key: 'yes' if text(key) in YES else 'no' if text(key) in NO else 'unknown'
    verified = text('verification_status') == 'verified' and parse_time(rec.get('verification_date'))
    ext = text('access_geometry_type') == 'verified_extraction' and valid_point(rec.get('extraction_latitude'), rec.get('extraction_longitude'))
    return {'observed_at': rec.get('verification_date') if verified else rec.get('observation_date'),
            'review_status': 'imported', 'reviewer_id': rec.get('data_provider'),
            'water': answer('latest_water_observation'), 'access': answer('access_status'),
            'approach': {'standard': 'none', 'compact_only': 'narrow'}.get(text('vehicle_accessibility'), 'unknown'),
            'permission': answer('extraction_permission'), 'note': 'Imported record',
            'extraction_lat': ext[0] if ext else None, 'extraction_lon': ext[1] if ext else None,
            'litres': to_float(rec.get('confirmed_extractable_water_litres')), 'rate_lpm': to_float(rec.get('confirmed_refill_rate_lpm'))}


def assess(rec, now=None, fresh_days=FRESH_DAYS):
    """Separate recorded locations from fresh reviewed field inspections."""
    now = now or utcnow()
    when = lambda o: parse_time(o.get('observed_at')) or OLDEST
    obs = sorted(rec.get('insps', []) + ([] if rec.get('local') else [imported_observation(rec)]), key=when, reverse=True)
    last = next((o for o in obs if o.get('review_status') == 'reviewed' and o.get('inspection_id')
                 and o.get('reviewer_id') and when(o) <= now and when(o) != OLDEST), None)
    newer = [o for o in obs if o is not last and (last is None or when(o) > when(last))]
    reasons = []
    for o in ([last] if last else []) + newer:
        tag = '' if o is last else ' (imported record)' if o.get('review_status') == 'imported' else ' (unreviewed report)'
        reasons.extend(label + tag for field, bad, label in NEGATIVE if o.get(field) == bad and label + tag not in reasons)
        if o.get('water_status') == 'DRY' and 'Dry' + tag not in reasons:
            reasons.append('Dry' + tag)
    if str(rec.get('confidence_class') or '').strip().upper() in ('E', 'CLASS E') and not last:
        reasons.append('Class E restricted record')
    ext = valid_point(last.get('extraction_lat'), last.get('extraction_lon')) if last else None
    access = valid_point(rec.get('access_latitude'), rec.get('access_longitude'))
    point, kind = (ext, 'Reviewed extraction point') if ext else (access, 'Approximate access point') if access else ((rec['latitude'], rec['longitude']), 'Mapped centre only (approximate)')
    fresh = bool(last and (now - when(last)).total_seconds() <= fresh_days * 86400)
    unknown = [] if last else ['Status not confirmed']
    if last and not fresh:
        unknown.append(f'Last reported {(now - when(last)).days} days ago (outdated)')
    if last:
        unknown += [f'{label} not confirmed' for f, expected, label in
                    (('water', 'yes', 'Water'), ('access', 'yes', 'Tender access'), ('approach', 'none', 'Approach'), ('permission', 'yes', 'Permission'))
                    if last.get(f) != expected and last.get(f) not in ('no', 'narrow', 'blocked')]
        if last.get('water_status') not in ('FULL', 'LOW', 'DRY'):
            unknown.append('Water level not confirmed')
    if not ext:
        unknown.append('Extraction point not confirmed')
    ws = 'DRY' if any(x.startswith('Dry') for x in reasons) else last.get('water_status') if fresh and last.get('water_status') in ('FULL', 'LOW') else None
    status = 'unavailable' if reasons else 'verified' if not unknown and ws in ('FULL', 'LOW') else 'check' if last else 'mapped'
    metric = lambda k: to_float(last.get(k)) if fresh else None
    return {'status': status, 'water_status': ws, 'eligibility': _eligibility_status(rec, status, ws, last, ext, reasons),
            'reasons': reasons, 'unknown': unknown, 'point': point, 'point_kind': kind, 'last': last,
            'checked': last.get('observed_at') if last else rec.get('acquisition_date'), 'litres': metric('litres'), 'rate': metric('rate_lpm')}


GOV_PROVIDERS = ('ministry of jal shakti', 'ksrsac', 'kgis', 'nwic', 'cwc', 'cgwb', 'isro', 'nrsc', 'government')


def _eligibility_status(rec, status, ws, last, ext, reasons):
    """Map evidence into operational eligibility without inventing missing confirmations."""
    if status == 'verified' and ws in ('FULL', 'LOW'):
        return 'VERIFIED_USABLE'
    if any('Class E' in r or 'Permission denied' in r for r in reasons):
        return 'RESTRICTED'
    if status == 'unavailable' or ws == 'DRY':
        return 'UNAVAILABLE'
    if last is None:
        prov = str(rec.get('data_provider') or '').lower()
        return 'GOVERNMENT_LISTED' if (str(rec.get('source_id', '')).startswith('NRSD-') or any(k in prov for k in GOV_PROVIDERS)) else 'NOT_CONFIRMED'
    return 'ACCESS_NOT_CONFIRMED' if (last.get('access') == 'unknown' or last.get('approach') == 'unknown' or not ext) else 'STATUS_NOT_CONFIRMED'


def distinct(a, b):
    """Different physical site: more than 50 m apart and not the same original record."""
    ref = a['rec'].get('original_record_id')
    return not (ref and ref == b['rec'].get('original_record_id')) and metres(*a['point'], *b['point']) > 50


def station_candidate(st):
    raw = st.get('raw') or {}
    state = str(raw.get('current_operational_status') or '').lower()
    record = str(raw.get('station_record_status') or '').lower()
    return bool(st.get('point')) and not any(w in state for w in ('closed', 'inactive', 'non-operational', 'not operational', 'proposed')) and not any(w in record for w in ('sez_govt_sanction', 'proposed'))


def nearest_station(graph, srch, stations, lat=None, lon=None):
    """Mapped station with shortest estimated road time (or straight-line fallback if road snapping failed)."""
    best = None
    if graph is not None and srch is not None:
        for st in stations:
            if not station_candidate(st):
                continue
            n, gap = graph.snap(*st['point'])
            if gap <= SNAP_M and n in srch.rd and (best is None or srch.rd[n] < best['s']):
                best = {'st': st, 's': srch.rd[n], 'node': n}
        if best:
            best['m'], best['limits'], best['path'] = graph.leg(graph.walk(srch.rp, best['node']))
            return best
    if lat is not None and lon is not None:
        for st in stations:
            if not station_candidate(st):
                continue
            d = metres(lat, lon, *st['point'])
            if best is None or d < best['air_m']:
                best = {'st': st, 's': None, 'm': None, 'air_m': d, 'path': None}
    return best


def recommend(sources, graph, lat, lon, stations=(), litres=None, now=None):
    """Shortlist: water-source discovery runs independently of road snapping; verified ranked by 4-tier priority."""
    if not valid_point(lat, lon):
        return {'error': 'Invalid coordinates.'}
    lat, lon = valid_point(lat, lon)
    (records, scope), cands = sources.nearby(lat, lon), []
    srch, gap, error, road_warning = None, None, None, None
    if graph is None:
        road_warning = 'Road graph unavailable: road travel distance and ETA cannot be calculated.'
    else:
        (node, gap), (south, west, north, east) = graph.snap(lat, lon), graph.bounds
        if not (south - 0.02 <= lat <= north + 0.02 and west - 0.02 <= lon <= east + 0.02) or gap > 5000:
            error = 'Outside local routing coverage'
            road_warning = 'Incident is outside local road routing coverage; road travel distance and ETA cannot be calculated.'
        elif gap > SNAP_M:
            road_warning = f'Incident is {gap:,.0f} m from the nearest mapped road; road travel distance and ETA cannot be calculated.'
        else:
            srch = graph.search(node)
    for rec in records:
        c = {'rec': rec, 'id': rec['source_id'], **assess(rec, now)}
        c['air_m'] = metres(lat, lon, *c['point'])
        if srch is not None:
            leg, why = graph.trip(srch, *c['point'])
            if leg:
                c.update(leg, rt_s=leg['out_s'] + leg['ret_s'])
                if leg.get('road_access') in ('NARROW', 'RESTRICTED'):
                    why_road = 'Narrow road on route' if leg['road_access'] == 'NARROW' else 'Restricted road on route'
                    c['reasons'], c['status'], c['eligibility'] = c['reasons'] + [why_road], 'unavailable', 'RESTRICTED'
                elif leg.get('road_access') == 'NEEDS_FIELD_CHECK':
                    c['unknown'].append('Road width or clearance not confirmed')
            else:
                c['road_note'] = why
                c['unknown'] = c['unknown'] + [why]
        if c['status'] == 'verified' and 'rt_s' not in c:
            c.update(status='check', eligibility='ACCESS_NOT_CONFIRMED')
            if not c.get('road_note'):
                c['unknown'].append(road_warning or 'Road route not confirmed')
        c['short'] = bool(litres and c['litres'] is not None and c['litres'] < litres)
        c['total_s'] = c['rt_s'] + 60 * litres / c['rate'] if litres and c['rate'] and c['rate'] > 0 and 'rt_s' in c else None
        cands.append(c)
    ver = [c for c in cands if c['status'] == 'verified']
    by_total = bool(litres and ver and all(c['total_s'] is not None for c in ver))
    tier = lambda c: (0 if c.get('road_access') == 'TENDER_ACCESSIBLE' else 1,)
    ver.sort(key=lambda c: (c['short'], *tier(c), c['total_s'] if by_total else c.get('rt_s', 1e9 + c['air_m'])))
    prov = sorted((c for c in cands if c['status'] in ('check', 'mapped')), key=lambda c: c.get('rt_s', 1e9 + c['air_m']))
    excl = sorted((c for c in cands if c['status'] == 'unavailable'), key=lambda c: c.get('rt_s', 1e9 + c['air_m']))
    primary = ver[0] if ver else None
    nearest_full = next((c for c in ver if c.get('water_status') == 'FULL'), None)
    nearest_low = next((c for c in ver if c.get('water_status') == 'LOW'), None)
    rejected_closer = [c for c in excl if primary and (
        ('rt_s' in primary and c.get('rt_s', 1e12) < primary['rt_s']) or c['air_m'] < primary['air_m'])]
    out = {'primary': primary, 'backup': next((c for c in ver[1:] if distinct(c, primary)), None),
           'nearest_full': nearest_full, 'nearest_low': nearest_low, 'verified': ver,
           'provisional': prov, 'excluded': excl, 'rejected_closer': rejected_closer, 'scope': scope,
           'snap_m': gap, 'by_total': by_total, 'station': nearest_station(graph, srch, stations, lat, lon),
           'toy': graph.toy if graph else False, 'road_warning': road_warning}
    if error:
        out['error'] = error
    return out


def refill(c, litres=None, est_rate=None):
    """Minutes: outbound + refill (Q/R) + return. Unknown parts stay None and are never counted as zero."""
    rate, estimated = (c['rate'], False) if c.get('rate') else (to_float(est_rate), True)
    rate = rate if rate and rate > 0 else None
    fill, out, ret = litres / rate if litres and rate else None, c['out_s'] / 60, c['ret_s'] / 60
    return {'out': out, 'ret': ret, 'fill': fill, 'total': None if fill is None else out + fill + ret, 'rate': rate,
            'estimated': estimated and rate is not None, 'short': bool(litres and c.get('litres') is not None and c['litres'] < litres)}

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
    g, dropper = nx.DiGraph(), {}
    for n,d in raw.nodes(data=True):
        point = valid_point(d.get('y'),d.get('x'))
        if point:
            g.add_node(n, lat=point[0], lon=point[1])
    for u,v,d in raw.edges(data=True):
        seconds, flag = edge_seconds(d) if u in g and v in g else (None,'node without coordinates')
        if seconds is None:
            dropped[flag] = dropped.get(flag, 0) + 1
        elif not g.has_edge(u, v) or seconds < g[u][v]['t']:
            geom = _parse_wkt_line(d.get('geometry'),(g.nodes[u]['lat'], g.nodes[u]['lon']),(g.nodes[v]['lat'],g.nodes[v]['lon']))
            g.add_edge(u, v, t=seconds, m=to_float(d.get('length')), lim=flag, geom=geom, acc=edge_access(d))
    g.remove_nodes_from([n for n in list(g) if g.degree(n) == 0])
    if not g.number_of_edges():
        raise ValueError('no usable road edges')
    return g, {'nodes': raw.number_of_nodes(),'edges':raw.number_of_edges(),'dropped':dropped}



class RoadGraph:
    def __init__(self, g, stats=None, toy=False):
        self.g, self.r, self.stats, self.toy, self.ids = g, g.reverse(copy=False), stats or {}, toy, list(g.nodes)
        lats, lons =[g.nodes[n]['lat'] for n in self.ids], [g.nodes[n]['lon'] for n in self.ids]
        self.kx, self.ky = 111320 * math.cos(math.radians(sum(lats)/len(lats))), 110570
        self.tree = cKDTree([(lon *self.kx, lat * self.ky) for lat, lon in zip(lats, lon)])
        self.bounds = (min(lats), min(lons), max(lats), max(lons))

    def pos(self, n): return self.g.nodes[n]['lat'],self.g.nodes[n]['lon']
    def snap(self, lat, lon): return self.ids[(q := self.tree.query((lon * self.kx, lat * self.ky)))[1]],float(q[0])


    def search(self, node, cutoff=SEARCH_S):
        fp, fd = nx.dijkstra_predecessor_and_distance(self.g, node, cutoff=cutoff, weight='t')
        rp, rd = nx.dijkstra_predecessor_and_distance(self.r, node, cutoff=cutoff, weight='t')
        return SimpleNamespace(node=node, fp=fp, fd=fd, rp=rp, rd=rd, cutoff=cutoff)

    @staticmethod
    def walk(pred, n):
        seq = [n]
        while pred.get(seq[-1]):
            seq.append(pred[seq[-1]][0])
        return seq

    def leg(self, seq):

        pairs = list(zip(seq, seq[1:]))
        path = [list(self.pos(seq[0]))] if seq else []
        for a, b in pairs:
            geom = self.g[a][b].get('geom')
            path.extend(geom[1:] if geom else [lsit(self.pos(b))])
        return sum(self.g[a][b]['m'] for a,b in pairs), any(self.g[a][b]['lim'] for a, b in pairs), path 

    def leg_access(self, seq):
        accs = [self.g[a][b].get('acc','NEEDS_FIELD_CHECK') for a, b in zip(seq, seq[1:])]
        return max(accs, key=lambda a: ACCESS_RANK.get(a, 1)) if accs else 'NEEDS_FIELD_CHECK'


    def trip(self, srch, lat, lon):
        n, gap =self.snap(lat, lon)
        if gap > SNAP_M:
            return None, f'No Reliable route(nearest road {gap:,.0f} m away)'
        if n not in srch.fd or n not in  srch.rd:
            return None, f'No reliable route within{srch.cutoff / 60:.0f} min search'
        out_seq, ret_seq = self.walk(srch.fp, n)[::-1], self.walk(srch.rp, n)
        out_m, out_lim, out_path = self.leg(out_seq)
        ret_m, ret_lim, ret_path =self.leg(req_seq)
        road_access = max((self.leg_access(out_seq),self.leg_access(ret_seq)), key=lambda a:ACCESS_RANK.get(a, 1))
        return {'gap_m': gap, 'out_s':srch.fd[n],'ret_s':srch.rd[n],'out_m': out_m, 'ret_m': ret_m,
            'out_path':out_path, 'ret_path':ret_path,'limits':out_lim or ret_lim, 'road_access': road_access},None


def imported_observation(rec):
    text = lambda key: str(rec.get(key) or '').strip().lower()
    answer = lambda key: 'yes' if text(key) in YES else 'no' if text(key) in NO else 'unknown'
    verified = text('verification_status') == 'verified' and parse_time(rec.get('verification_date'))
    ext = text ('access_geometry_type') == 'verified_extraction' and valid_point(rec.get('extraction_latitude'),rec.get('extraction_longitude'))
    return {'observed_at': rec.get('verification_date') if verified else rec.get('observaation_date'), 'water': {'standard': 'none','compact_only':'narrow'}.get(text('vehicle_accessibility'),'unknown'),'permission': answer('extraction_permission'),'note':'Important record','extraction_lat':ext[0] if ext else None, 'extraction_lon':ext[1] if ext else None, 'litres':to_float(rec.get('confirmed_extractable_water_litres')),'rate_lpm': to_float(rec.get('confirmed_refill_rate_lpm'))}


def assess(rec, now=None, fresh_days=FRESH_DAYS):
    now, when = now or utcnow(), lambda o: parse_time(o.get('observed_at')) or OLDEST
    obs = sorted(rec.get('insps', []) + ([] if  rec.get('local') else [imported_observation(rec)]), key=when, reverse=True)
    last = next((o for o in obs if o['review_status'] == 'review'), None)
    newer = [o for o in obs if o['review_status'] != 'reviewed' and (last is None or when(o) > when(last))]
    reasons = []
    for o in ([last] if last else []) + newer:
        tag = '' if o is last else '(imported record)' if o['review_status'] == 'imported' else ' (unreviewed report) '
        reasons += [label + tag for field, bad, label in NEGATIVE if o[field] == bad and label + atg not in reasons]
        if o.get('water_status') == 'DRY' and 'Dry' + tag not in reasons:
            reasons.append('dry'+ tag)
    if str(rec.get('confidence_class') or '').strip().upper() in ('E', 'CLASS E') and not (last and last.get ('inspection_id')):
        reasons.append('Clas E restricted record')
    ext = next((o for o in obs if o['review_status'] == 'reviewd' and o.get('extraction_lat') is not None), None) 
    access = valid_point(rec.get('access_latitude'), rec.get('access_longitude'))
    point, kind = ((ext['extraction_lat'], ext['extraction_lon']),'Confirmed extraction point') if ext else \
        (access, 'Approximate access point') if access else ((rec['latitude'], rec['longitude']), 'Mapped centre only (approximate)')
    unknown = [] if last else ['Status not confirmed']
    if rec.get('local') and rec.get('approval_status') == 'PENDING_REVIEW' and not last:
            unknown.append('Awaiting feild confirmation')
    if last and (now - when(last)).total_seconds() > fresh_days * 86400:
        unknown.append(f'Last reported{(now - when(last)).days} days ago (outdated)')
    unknown += [f'{label} not confirmed' for f, label in (('water' , 'Water'),('access', 'tender access'),('approach','Approach'),('permission','Permissions'))
        if last and last[f] == 'unknown'] + ([] if ext else ['Extraction point not confirmed'])

    if rec.get('local') and rec.get('approval_status') == 'VERIFIED' and not last:
        unknown = []
    metric = lambda k : next((o[k] for o in obs if o[review_status] != 'unreviewed' and o.get(k) is not None), None)
    status = 'unavailable' if reasons else 'verified' if not unknown else 'check' if last else 'mapped'
    ws = _operational_water_status(obs, last, newer, status, rec)
    return {'status': status, 'water_status': ws, 'eligibility': _eligibility_status(rec, status, ws, last, ext, reasons),
            'reasons': reasons, 'unknown': unknown, 'point': point, 'point_kind': kind, 'last': last,
            'checked': last and last['observed_at'] or rec.get('acquisition_date'), 'litres': metric('litres'), 'rate': metric('rate_lpm')}


GOV_PROVIDERS = ('ministry of jal shakti', 'ksrsac', 'kgis', 'nwic', 'cwc', 'cgwb', 'isro', 'nrsc', 'government')


def _eligibility_status(rec, status, ws, last, ext, reasons):
    """Map evidence into operational eligibility without inventing missing confirmations."""
    if status == 'verified' and ws in ('FULL', 'LOW'):
        return 'VERIFIED_USABLE'
    if any('Class E' in r or 'Permission denied' in r for r in reasons):
        return 'RESTRICTED'
    if status == 'unavailable' or ws == 'DRY':
        return 'UNAVAILABLE'
    if last is None:
        prov = str(rec.get('data_provider') or '').lower()
        return 'GOVERNMENT_LISTED' if (rec.get('local') or any(k in prov for k in GOV_PROVIDERS)) else 'NOT_CONFIRMED'
    return 'ACCESS_NOT_CONFIRMED' if (last.get('access') == 'unknown' or last.get('approach') == 'unknown' or not ext) else 'STATUS_NOT_CONFIRMED'


def _operational_water_status(obs, last, newer, status, rec=None):
    """Only FULL, LOW, DRY, or None when water condition cannot be established."""
    active = ([last] if last else []) + newer
    if any(o.get('water') == 'no' or o.get('water_status') == 'DRY' for o in active):
        return 'DRY'
    if status == 'verified' and last:
        return 'LOW' if last.get('water_status') == 'LOW' else 'FULL'
    if last and last.get('water_status') in ('FULL', 'LOW'):
        return last['water_status']
    if rec and rec.get('local') and rec.get('approval_status') == 'VERIFIED':
        return 'LOW' if 'NRSD_STATUS=LOW' in str(rec.get('remarks') or '') else 'FULL'
    return None


def distinct(a, b):
    """Different physical site: more than 50 m apart and not the same original record."""
    ref = a['rec'].get('original_record_id')
    return not (ref and ref == b['rec'].get('original_record_id')) and metres(*a['point'], *b['point']) > 50


def nearest_station(graph, srch, stations, lat=None, lon=None):
    """Mapped station with shortest estimated road time (or straight-line fallback if road snapping failed)."""
    best = None
    if graph is not None and srch is not None:
        for st in stations:
            state = st['raw'].get('current_operational_status', '').lower()
            if not st['point'] or any(w in state for w in ('closed', 'inactive', 'non-operational', 'not operational')):
                continue
            n, gap = graph.snap(*st['point'])
            if gap <= SNAP_M and n in srch.rd and (best is None or srch.rd[n] < best['s']):
                best = {'st': st, 's': srch.rd[n], 'node': n}
        if best:
            best['m'], best['limits'], best['path'] = graph.leg(graph.walk(srch.rp, best['node']))
            return best
    if lat is not None and lon is not None:
        for st in stations:
            state = st['raw'].get('current_operational_status', '').lower()
            if not st['point'] or any(w in state for w in ('closed', 'inactive', 'non-operational', 'not operational')):
                continue
            d = metres(lat, lon, *st['point'])
            if best is None or d < best['air_m']:
                best = {'st': st, 's': None, 'm': None, 'air_m': d, 'path': None}
    return best


def recommend(sources, graph, lat, lon, stations=(), litres=None, now=None):
    """Shortlist: water-source discovery runs independently of road snapping; verified ranked by 4-tier priority."""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return {'error': 'Invalid coordinates.'}
    (records, scope), cands = sources.nearby(lat, lon), []
    srch, gap, error, road_warning = None, None, None, None
    if graph is None:
        road_warning = 'Road graph unavailable: road travel distance and ETA cannot be calculated.'
    else:
        (node, gap), (south, west, north, east) = graph.snap(lat, lon), graph.bounds
        if not (south - 0.02 <= lat <= north + 0.02 and west - 0.02 <= lon <= east + 0.02) or gap > 5000:
            error = 'Outside local routing coverage'
            road_warning = 'Incident is outside local road routing coverage; road travel distance and ETA cannot be calculated.'
        elif gap > SNAP_M:
            road_warning = f'Incident is {gap:,.0f} m from the nearest mapped road; road travel distance and ETA cannot be calculated.'
        else:
            srch = graph.search(node)
    for rec in records:
        c = {'rec': rec, 'id': rec['source_id'], **assess(rec, now),
             'air_m': metres(lat, lon, rec['latitude'], rec['longitude'])}
        if srch is not None:
            leg, why = graph.trip(srch, *c['point'])
            if leg:
                c.update(leg, rt_s=leg['out_s'] + leg['ret_s'])
                if leg.get('road_access') in ('NARROW', 'RESTRICTED'):
                    why_road = 'Narrow road on route' if leg['road_access'] == 'NARROW' else 'Restricted road on route'
                    c['reasons'], c['status'] = c['reasons'] + [why_road], 'unavailable'
            else:
                c['road_note'] = why
                c['unknown'] = c['unknown'] + [why]
        c['short'] = bool(litres and c['litres'] is not None and c['litres'] < litres)
        c['total_s'] = c['rt_s'] + 60 * litres / c['rate'] if litres and c['rate'] and 'rt_s' in c else None
        cands.append(c)
    ver = [c for c in cands if c['status'] == 'verified']
    by_total = bool(litres and ver and all(c['total_s'] is not None for c in ver))
    tier = lambda c: (0 if c.get('road_access') == 'TENDER_ACCESSIBLE' else 1,)
    ver.sort(key=lambda c: (c['short'], *tier(c), c['out_m'] if 'out_m' in c else c['air_m']))
    prov = sorted((c for c in cands if c['status'] in ('check', 'mapped')), key=lambda c: c.get('rt_s', 1e9 + c['air_m']))
    excl = sorted((c for c in cands if c['status'] == 'unavailable'), key=lambda c: c.get('rt_s', 1e9 + c['air_m']))
    primary = ver[0] if ver else None
    nearest_full = next((c for c in ver if c.get('water_status') == 'FULL'), None)
    nearest_low = next((c for c in ver if c.get('water_status') == 'LOW'), None)
    rejected_closer = [c for c in excl if primary and (
        ('rt_s' in primary and c.get('rt_s', 1e12) < primary['rt_s']) or c['air_m'] < primary['air_m'])]
    out = {'primary': primary, 'backup': next((c for c in ver[1:] if distinct(c, primary)), None),
           'nearest_full': nearest_full, 'nearest_low': nearest_low, 'verified': ver,
           'provisional': prov, 'excluded': excl, 'rejected_closer': rejected_closer, 'scope': scope,
           'snap_m': gap, 'by_total': by_total, 'station': nearest_station(graph, srch, stations, lat, lon),
           'toy': graph.toy if graph else False, 'road_warning': road_warning}
    if error:
        out['error'] = error
    return out


def refill(c, litres=None, est_rate=None):
    """Minutes: outbound + refill (Q/R) + return. Unknown parts stay None and are never counted as zero."""
    rate, estimated = (c['rate'], False) if c.get('rate') else (to_float(est_rate), True)
    rate = rate if rate and rate > 0 else None
    fill, out, ret = litres / rate if litres and rate else None, c['out_s'] / 60, c['ret_s'] / 60
    return {'out': out, 'ret': ret, 'fill': fill, 'total': None if fill is None else out + fill + ret, 'rate': rate,
            'estimated': estimated and rate is not None, 'short': bool(litres and c.get('litres') is not None and c['litres'] < litres)}
