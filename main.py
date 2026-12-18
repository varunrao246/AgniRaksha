


import asyncio
import math


import asyncio
import math
import os
from types import SimpleNamespace

from fastapi import Response
from nicegui import app, background_tasks, run,ui 

import data
import routing

HOST, PORT = os.environ.get('AGNI_HOST','127.0.0.1'),int(os.environ.get('AGNI_PORT','8083'))
MAX_MARKERS=int(os.environ.get('AGNI_MAX_MARKERS',100))
OSM_URL='https://tile.openstreetmap.org/{z}/{x}/{y}.png'
OSM_ATTR='&copy; <a href ="https://tile.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
WS_COLOR={'FULL': '#15803d','LOW': '#b45309', 'DRY': '#dc2626', None: '#64748b'}
COLOR={'verified':'#1d4ed8','check':'#b45309','mapped':'#64748b','unavailable':'#6b7280'}
ACCESS_LABEL={'TENDER_ACCESSIBLE':'Tender accessible', 'NARROW': 'Narrow road','RESTRICTED': 'Restricted road', 'NEEDS_FIELD_CHECK': 'Width not recorded'}
YNU ={'yes':'Yes','no':'No','unknown':'Not confirmed'}
FIELDS={'water':('Water present',YNU),'access': ('Tender access', YNU),'permission':('Permission',YNU),
    'approach':('Approach',{'none':'No restriction reported','narrow':'Narrow','blocked':'Blocked','unknown':'Not confirmed'})}
PROVENANCE = (('data_provider', 'Provider'), ('original_record_id', 'Source reference '),('source_url', 'Source URL'), ('notes','Notes'))
STYLE = {'water':{'radius': 7,'weight':1.5, 'color': '#ffffff', 'fillOpacity': 0.95}, 
    'selection': {'radius':12,'weight':3,'color':'#0f172a','fill': False},
    'station_hl': {'radius': 14, 'weight': 3,'color':'#b91c1c', 'fillColor': '#f97316','fillOpacity': 0.85},
    'incident' : { 'radius': 9, 'weight' :3 , 'color': '#ffffff', 'fillColor': '#dc2626', 'fillOpacity':1},
    'station_route': {'color': '#dc2626','weight':4,'dashArray':'6 6','opacity':0.85},
    'road':{'color':'#1e293b','weight':5,'opacity':0.85},
    'return':{'color': '#7c3aed','weight':2,'dashArray':'8 8'},
    'gap':{'color':'#64748b','weight':2,'dashArray':'2 6'}}
MUTED, TINY, FLAT = 'text-sm text-slate-600', 'text-xs text-slate-500', 'flat dense no-caps'
TOGGLE, BOX = 'no-caps unelevated toggle-color=blue-grey-9 text-color=blue-grey-9', 'border border-slate-300 rounded'

RES=data.open_resources()
GRAPH = SimpleNamespace(graph=None, loading=True,ready=asyncio.Event())
CENTER = (RES.tiles.center if RES.tiles else None) or (16.158405, 74.773122)

async def startup():
    try:
        if RES.registry:
            await run.io_bound(RES.registry.summarize)
    except Exception as e:
        RES.problems.append(f'Registry summary failed: {e}')
    try:
        if RES.graph_path:
            GRAPH.graph=routing.RoadGraph(*await run.cpu_bound(routing.read_graph, RES.graph_path))
    except Exception as e:
        RES.problems.append(f'{RES.graph_path.name}: {e}')
    GRAPH.loading = False
    GRAPH.ready.set()

app.on_startup(lambda: background_tasks.create(startup(),name='load-data'))

@app.get('/tiles/{z}/{x}/{y}.png')
def tile(z: int, x: int, y: int):
    body = RES.tiles.tile(z, x, y) if RES.tiles else None
    return Response(body, media_type='image/png', headers={'Cache-Control': 'max-age=86400'}) if body \
        else Response(status_code=404)

def minutes(seconds):
    return 'Unknown' if seconds is None else '<1 min' if seconds < 30 else f'{seconds / 60:.0f} min'

def day(text):
    t= data.parse_time(text)
    return 'Not recorded' if not t else t.astimezone().strftime('%d %b %Y, %H:%M') if 'T' in str(text) \
        else t.strftime('%d %b %Y')

def station_is_operational(st):
    rec_status=str(st['raw'].get('station_record_status') or '').lower()
    return bool(st['point']) and 'sez_govt_sanction' not in rec_status and 'proposed' not in rec_status

def station_confirmed_phone(st):
    r=st['raw']
    if r.get('operationally_verified')=='1' or (r.get('contact_crosscheck_source_url') or '').strip():
        return r.get('station_phone') or None
    return None

def name_of(rec):
    kind=str(rec.get('source_type') or 'water source').replace('_',' ')
    return rec.get('source_name') or f"{kind.capitalize()} {rec['source_id']}"

def place_of(rec):
    return ', '.join(str(rec[k]) for k in ('village', 'taluk') if rec.get(k)) or 'Locality not recorded'

def shown(value, missing='Not recorded', unit =' '):
    return missing if value in (None,'') else f'{value:,.0f}{unit}' if isinstance(value,float) else f'{value}{unit}'

def _lbl(text, cls=''):
    return ui.label(text).classes(cls)

def _col(cls='w-full gap-2'):
    return ui.column().classes(cls)

def _row(cls='w-full gap-2 no-wrap'):
    return ui.row().classes(cls)

def title_row(title, subtitle, status=None, ws=None):
    with _row('w-full items-start justify-between no-wrap'):
        with _col('gap-0 min-w-0'):
            _lbl(title, 'text-lg font-semibold leading-snug')
            _lbl(subtitle,MUTED)
        if ws in data.WATER_STATUSES or status:
            col= WS_COLOR.get(ws, COLOR.get(status, '#64748b'))
            txt=f'{ws} WATER' if ws in data.WATER_STATUSES else 'Status not confirmed'
            with _row('items-center gap-1 no-wrap shrink-0'):
                ui.icon('circle', size='10px', color=col)
                _lbl(txt, 'text-xs font-semibold').style(f'color: {col}')

def pairs(rows):
    with ui.grid(columns='auto 1fr').classes('w-full gap-x-4 gap-y-1 text-sm'):
        for key, value in rows:
            _lbl(key, 'text-slate-500')
            _lbl(str(value), 'break-words min-w-0')

def warnings(c):
    notes =[] if c['status'] == 'verified' else list(c['reasons'] or c['unknown'])
    ra= c.get('road_access')
    if ra in ('NARROW', 'RESTRICTED','NEEDS_FIELD_CHECK'):
        notes.append({'NARROW': 'Road on route is narrow', 'RESTRICTED': 'Route has size/weight limits or private access', 'NEEDS_FIELD_CHECK': 'Road width not recorded in graph'}[ra])
    elif c.get('limits'):
            notes.append('Route has recorded size/weight limits of private access')
    if c.get('gap_m',0) > 50:
            notes.append(f"Access point {c['gap_m']:,.0f} m from the mapped road (straight line)")
    if c.get('short'):
            notes.append(f"confirmed {c['litres']:,.0f} L is less than the required volume ")
    return notes

@ui.page('/',title='Agni Raksha')
def index():
    ui.query('.nicegui-content').classes('p-0 gap-0')
    ui.query('body').classes('bg-slate-100')
    s = SimpleNamespace(src=data.Sources(RES.registry, RES.store), incident=None, result=None,busy=False, token=0, selected = None, litres=None, est_rate=None, base=None, layers={} , hits={}, water=[], route = None, top=None, open={}, rows=[], page=1, list_token=0, refill_needed=True, seen=RES.store and RES.store.version, inc_lat=None, inc_lon=None, map_layer='both', basemap='offline', query={'text': '','type': '','water_status': '','authority': '',  'scope': 'all', 'inventory': 'all'})
    def clear(*kinds):
        for k in kinds:
            [m.remove_layer(l) for l in s.layers.pop(k, [])]
            s.hits.pop(k, None)

    def draw(kind, shape, where, style, key=None):
        """Markers are non-interactive (clicks are matched in hit()); lines swallow clicks, never placing incidents."""
        base = {'interactive': False} if shape == 'circleMarker' else {'bubblingMouseEvents': False}
        s.layers.setdefault(kind, []).append(m.generic_layer(name=shape, args=[where, {**base, **style}]))
        if key: s.hits.setdefault(kind, []).append((*where, key))

    def set_basemap(mode):
        s.basemap = mode
        if s.base:
            m.remove_layer(s.base)
        t, s.base = RES.tiles, None
        if mode == 'online':
            s.base = m.tile_layer(url_template=OSM_URL, options={'maxZoom': 19, 'attribution': OSM_ATTR})
        elif t:
            s.base = m.tile_layer(url_template='/tiles/{z}/{x}/{y}.png', options={'minZoom': t.minzoom, 'maxNativeZoom': t.maxzoom, 'maxZoom': 18, 'attribution': t.attribution, **({'bounds': t.bounds} if t.bounds else {})})
        note = 'OpenStreetMap (best effort). Switch to Offline if tiles fail.' if mode == 'online' else '' if t else 'No offline basemap: belagavi_offline_map.mbtiles missing'
        basemap_note.set_text(note)
        basemap_note.set_visibility(bool(note))

    def draw_water(items=None):
        if items is not None:
            clear('water')
            s.water = items[:MAX_MARKERS] if s.map_layer in ('water', 'both') else []
            for rec, status in s.water:
                draw('water', 'circleMarker', [rec['latitude'], rec['longitude']], {**STYLE['water'], 'fillColor': COLOR[status]}, rec['source_id'])
        clear('selection')
        for rec, _ in (x for x in s.water if x[0]['source_id'] == s.selected):
            draw('selection', 'circleMarker', [rec['latitude'], rec['longitude']], STYLE['selection'])
        map_key.refresh()

    async def draw_route(c=None):
        clear('route')
        inc, legs , fit_pts = list(s.incident or ()), [], ([list(s.incident)] if s.incident else [])
        st = (s.result or {}).get('station')
        if st and st.get('st') and st['st'].get('point'):
            fit_pts.append(list(st['st']['point']))
        if inc and st and st.get('path'):
            st_p = st['path']
            legs.append((st_p, 'station_route'))
        if inc and c and s.refill_needed:
            fit_pts.append(list(c['point']))
            if c.get('out_path'):
                out_p, ret_p = c['out_path'], c.get('ret_path') or []
                legs += [([inc, out_p[0]], 'gap'), ([out_p[-1], list(c['point'])], 'gap'), (out_p, 'road'),(ret_p, 'return')]
        for path, style in legs:
            if len(path) >= 2:
                draw('route','polyline',path,STYLE[style])
        s.route=bool(legs)
        if len(fit_pts) >=2:
            m.run_map_method('fitBounds', fit_pts, {'padding': [40, 40], 'maxZoom': 14})
        map_key.refresh()
    def draw_stations(highlight_id=None):
        clear('stations')
        if s.map_layer in ('stations','both') or highlight_id:
            for st in (x for x in RES.stations if station_is_operational(x)):
                is_hl = bool(highlight_id and st['id'] == highlight_id)
                if not is_hl and s.map_layer not in ('stations', 'both'):
                    continue
                if is_hl:
                    draw('stations', 'circleMarker', list(st['point']), STYLE['station_hl'])
                s.layers.setdefault('stations', []).append(
                    m.marker(latlng=st['point'], options={'interactive': False, 'keyboard':False,
                    'alt': 'Nearest fire station' if is_hl else 'Official fire station'})) 
                s.hits.setdefault('stations',[]).append((*st['point'], st['id']))
        map_key.refresh()

    def hit(lat, lon, zoom):
        def pixel(la, lo):
            sc = 256 * 2 ** zoom
            return (lo+180)/360*sc, (1 -math.asinh(math.tan(math.radians(la)))/math.pi)/2*sc
        x,y = pixel(lat,lon)
        best, gap = None, 14.0
        for kind in ('incident', 'water', 'stations'):
            for hlat, hlon, key in s.hits.get(kind, []):
                hx,hy = pixel(hlat, hlon)
                if (d := math.hypot(hx - x,hy - (20 if kind == 'stations' else 0) -y))<gap:
                    best, gap = (kind, key), d
        return best

    @ui.refreshable
    def map_key():
        hl_st = bool((s.result or {}).get('station'))
        items = ([('#dc2626', 'circle', 'Incident')] if s.incident else []) + ([('#1d4ed8', 'circle', 'Reviewed candidate')] if any(status == 'verified' for _, status in s.water) else []) + ([('#64748b', 'circle', 'Candidate — confirm access')] if any(status != 'verified' for _, status in s.water) else []) + \
                ([('#ea580c', 'place', 'Nearest fire station')] if hl_st else []) + \
                ([('#2a81cb', 'place', 'Official fire station')] if s.layers.get('stations') else []) + \
                ([('#dc2626', 'horizontal_rule', 'Station route'), ('#1e293b', 'horizontal_rule', 'Water path out'), ('#7c3aed', 'more_horiz', 'Return path'), ('#64748b', 'more_horiz', 'Off-road gap')] if s.route else [])
        with _row('bg-white/95 border border-slate-200 rounded px-2 py-1 gap-x-3 text-xs text-slate-700') as key_row:
            key_row.set_visibility(bool(items))
            for color, icon, text in items:
                with _row('items-center gap-1 no-wrap'):
                    ui.icon(icon, size='14px', color=color)
                    _lbl(text)

    def candidates():
        return sum(((s.result or {}).get(k)or [] for k in ('verified', 'provisional','excluded')),[])
    
    def find(sid): return next ((c for c in candidates() if c['id'] == sid), None)

    async def on_click(e):
        lat, lon = (e.args.get('latlng') or {}).get('lat'), (e.args.get('latlng') or {}).get('lng')
        if lat is None or lon is None: return
        found = hit(lat, lon, e.args.get('zoom', m.zoom))
        if found and found[0] == 'water': await select_source(found[1])
        elif found and found[0] == 'stations': show_station(found[1])
        elif not found and tabs.value == 'incident': await place_incident(lat, lon)

    async def place_incident(lat, lon):
        s.incident, s.selected, s.result = (lat, lon), None, None
        s.inc_lat, s.inc_lon = round(lat, 6), round(lon, 6)
        clear('incident')
        draw('incident', 'circleMarker', list(s.incident), STYLE['incident'], 'incident')
        incident_view.refresh()
        await draw_route()
        await compute()

    async def submit_coords():
        pt = data.valid_point(s.inc_lat, s.inc_lon)
        if not pt:
            return ui.notify('Enter valid WGS84 latitude (-90..90) and longitude (-180..180)', type='warning')
        m.set_center(pt)
        m.set_zoom(max(m.zoom, 13))
        await place_incident(*pt)

    async def use_gps():
        try:
            pos = await ui.run_javascript(
                'new Promise((res, rej) => navigator.geolocation ? navigator.geolocation.getCurrentPosition('
                'p => res([p.coords.latitude, p.coords.longitude]), e => rej(e.message), {timeout: 8000}) : rej("GPS unavailable"))', timeout=10)
            if isinstance(pos, list) and len(pos) == 2:
                s.inc_lat, s.inc_lon = round(pos[0], 6), round(pos[1], 6)
                await submit_coords()
        except Exception as e:
            ui.notify(f'GPS capture unavailable: {e}', type='warning')

    def has_reviewed_access(a):
        last = a.get('last') or {}
        return bool(last.get('inspection_id') and last.get('review_status') == 'reviewed'
                    and all(last.get(k) == 'yes' for k in ('water', 'access', 'permission'))
                    and last.get('approach') == 'none')

    async def compute():
        """Recompute the shortlist; the old result is hidden meanwhile and discarded if superseded."""
        if not s.incident:
            return
        s.token += 1
        token, s.busy, s.seen = s.token, True, RES.store and RES.store.version
        incident_view.refresh()
        if GRAPH.loading:
            await GRAPH.ready.wait()
        try:
            result = await run.io_bound(routing.recommend, s.src, GRAPH.graph, *s.incident, RES.stations, s.litres)
        except Exception as e:
            result = {'error': f'Calculation failed: {e}'}
        if token != s.token:
            return
        reviewed = [c for c in result.get('verified', []) if has_reviewed_access(c)]
        unchecked = [c for c in result.get('verified', []) if not has_reviewed_access(c)]
        if unchecked:
            for c in unchecked:
                c.update(status='mapped', water_status=None, unknown=['Operational confirmation required'])
            result.update(verified=reviewed, provisional=unchecked + result.get('provisional', []),
                          primary=reviewed[0] if reviewed else None, backup=None, rejected_closer=[],
                          nearest_full=next((c for c in reviewed if c.get('water_status') == 'FULL'), None),
                          nearest_low=next((c for c in reviewed if c.get('water_status') == 'LOW'), None))
            if reviewed:
                result['backup'] = next((c for c in reviewed[1:] if routing.distinct(c, reviewed[0])), None)
        s.busy, s.result = False, result
        first = result.get('primary')
        s.selected = first['id'] if first and (not find(s.selected) or first['id'] != s.top) else (s.selected if find(s.selected) else None)
        s.top = first and first['id']
        st_id = ((result.get('station') or {}).get('st') or {}).get('id')
        draw_stations(st_id)
        if tabs.value != 'sources':
            draw_water([(c['rec'], c['status']) for c in result.get('verified', []) + result.get('provisional', [])] if s.refill_needed else [])
        await draw_route(find(s.selected))
        incident_view.refresh()

    async def select_source(sid):
        s.selected = sid
        draw_water()
        if tabs.value == 'incident' and find(sid):
            await draw_route(find(sid))
            incident_view.refresh()
        else:
            await open_details(sid)

    def reset():
        s.token += 1
        s.incident = s.result = s.selected = s.route = s.top = s.inc_lat = s.inc_lon = None
        s.busy, s.water = False, []
        clear('incident', 'route', 'selection', 'water')
        draw_stations(None)
        map_key.refresh()
        incident_view.refresh()

    async def set_litres(e):
        s.litres = e.value if e.value and e.value > 0 else None
        await compute()

    def fold(key, title):
        return ui.expansion(title, value=s.open.get(key, False), on_value_change=lambda e: s.open.__setitem__(key, e.value)).props('dense').classes('w-full border border-slate-200 rounded text-sm')

    async def set_refill(e):
        s.refill_needed = bool(e.value)
        r = s.result or {}
        draw_water([(c['rec'], c['status']) for c in r.get('verified', []) + r.get('provisional', [])] if s.refill_needed else [])
        await draw_route(find(s.selected))
        incident_view.refresh()

    def source_card(c):
        ws = c.get('water_status')
        with _col('w-full gap-1 border border-slate-200 rounded p-3' + (' ring-2 ring-slate-800' if c['id'] == s.selected else '')):
            _lbl('Recommended candidate — confirm before use', 'text-xs font-semibold uppercase tracking-wide text-slate-500')
            title_row(name_of(c['rec']), f"{str(c['rec'].get('source_type') or '').replace('_', ' ')} · {place_of(c['rec'])}", c['status'], ws=ws)
            with _row('items-baseline gap-2'):
                if 'rt_s' in c:
                    _lbl(f"{c['out_m'] / 1000:.2f} km", 'text-2xl font-semibold')
                    _lbl(f"road ({c['air_m'] / 1000:.2f} km air · {minutes(c['rt_s'])} round trip, est.)", MUTED)
                else:
                    _lbl(f"{c['air_m'] / 1000:.2f} km", 'text-2xl font-semibold')
                    _lbl('(straight-line distance; road route unavailable)', MUTED)
            if ws == 'LOW':
                _lbl('Limited water available — additional refill time or an alternative source may be required.', 'text-xs font-medium text-orange-700 bg-orange-50 border border-orange-200 rounded px-2 py-1')
            _lbl(f"Access: {ACCESS_LABEL.get(c.get('road_access'), c['point_kind'])} · Govt updated: {day(c['checked'])}", MUTED)
            if 'rt_s' in c:
                _lbl(f"Out {minutes(c['out_s'])} · {c['out_m'] / 1000:.1f} km   Return {minutes(c['ret_s'])} · {c['ret_m'] / 1000:.1f} km", 'text-sm')
            for note in warnings(c):
                _lbl(note, 'text-sm text-amber-800')
            ui.button('View details', on_click=lambda: open_details(c['id'])).props(FLAT + ' align=left')

    def candidate_row(c, title=None):
        border = 'border-slate-800 bg-slate-50' if c['id'] == s.selected else 'border-slate-200'
        with ui.item(on_click=lambda: select_source(c['id'])).props('dense').classes(f'w-full border rounded {border}'):
            with ui.item_section().props('avatar').classes('min-w-0 pr-2'):
                ui.icon('circle', size='12px', color=WS_COLOR.get(c.get('water_status'), COLOR[c['status']]))
            with ui.item_section():
                ui.item_label((f'{title}: ' if title else '') + name_of(c['rec'])).classes('font-medium')
                ui.item_label(f"{c.get('water_status') or 'Not confirmed'} WATER · {c['air_m'] / 1000:.2f} km · " + ('; '.join(warnings(c)[:2]) or f"Updated {day(c['checked'])}")).props('caption')
            with ui.item_section().props('side'):
                ui.item_label(minutes(c['rt_s']) if 'rt_s' in c else f"{c['air_m'] / 1000:.1f} km air").classes('text-sm font-semibold text-slate-900')
                ui.button(icon='info').props('flat round dense size=sm').on('click.stop', lambda: open_details(c['id']))

    def refill_section(r):
        c = next((x for x in (find(s.selected), r['primary']) if x and 'rt_s' in x), None)
        with fold('refill', 'Refill estimate'), _col('w-full gap-2 px-3 pb-3'):
            ui.number('Required litres', value=s.litres, min=0, step=500, on_change=set_litres).props('dense outlined debounce=800').classes('w-full')
            if not c:
                return _lbl('Select a source with a computed route.', MUTED)
            est, mins = routing.refill(c, s.litres, s.est_rate), lambda v: 'Unknown' if v is None else f'{v:.0f} min'
            pairs([('Source', name_of(c['rec'])), ('Outbound', mins(est['out'])), ('Refill', mins(est['fill'])), ('Return', mins(est['ret'])), ('Total', mins(est['total']))])

    @ui.refreshable
    def incident_view():
        _lbl('Report Fire Incident', 'text-base font-semibold text-slate-900')
        _lbl('Enter coordinates, use GPS, or click directly on the map.', TINY)
        with _row():
            ui.number('Latitude', value=s.inc_lat, format='%.6f', on_change=lambda e: setattr(s, 'inc_lat', e.value)).props('dense outlined').classes('flex-1')
            ui.number('Longitude', value=s.inc_lon, format='%.6f', on_change=lambda e: setattr(s, 'inc_lon', e.value)).props('dense outlined').classes('flex-1')
        ui.button('Use My Location', icon='my_location', on_click=use_gps).props('outline no-caps dense').classes('w-full')
        ui.button('Submit Incident', icon='local_fire_department', on_click=submit_coords).props('unelevated no-caps color=red-9').classes('w-full min-h-10 font-semibold')
        if not s.incident:
            return
        with _row('w-full items-center justify-between pt-2 border-t border-slate-200'):
            _lbl(f'Incident: {s.incident[0]:.5f}, {s.incident[1]:.5f}', 'text-sm font-semibold text-slate-900')
            ui.button('Clear', icon='restart_alt', on_click=reset).props(FLAT)
        r = s.result
        if s.busy or r is None:
            with _row('items-center gap-2 text-slate-600'):
                ui.spinner(size='sm')
                _lbl('Loading road network…' if GRAPH.loading else 'Finding usable water sources…')
            return
        if r.get('error') and not r.get('verified') and not r.get('station'):
            return _lbl(r['error'], 'text-sm font-medium text-red-800')
        if r.get('road_warning'):
            with _col('w-full gap-1 bg-amber-50 border border-amber-200 rounded p-2'):
                _lbl(r['road_warning'], 'text-xs font-medium text-amber-900')
        st = r.get('station')
        with _col('w-full gap-1 border border-red-200 bg-red-50/50 rounded p-3'):
            _lbl('NEAREST FIRE STATION (DISPATCH)', 'text-xs font-bold uppercase tracking-wide text-red-900')
            if st:
                st_tel = station_confirmed_phone(st['st'])
                _lbl(st['st']['name'], 'text-base font-semibold text-slate-900')
                if st.get('m') is not None:
                    _lbl(f"Road distance: {st['m'] / 1000:.1f} km · Estimated travel: {minutes(st['s'])}", 'text-sm text-slate-800')
                else:
                    _lbl(f"Straight-line distance: {st['air_m'] / 1000:.1f} km · Road route unavailable", 'text-sm text-slate-800')
                _lbl(f"Contact: {st_tel or '101 / 112 (Fire Control Room)'}", 'text-sm font-medium text-slate-900')
                _lbl('Crew dispatches from station using onboard tender water first.', TINY)
                ui.button('Station details', on_click=lambda: show_station(st['st']['id'])).props(FLAT + ' align=left')
            else:
                _lbl(f'No operational station mapped within {routing.SEARCH_S / 60:.0f} min search. Call 101 / 112.', 'text-sm text-red-900')
        ui.checkbox('Additional water / tender refill needed', value=s.refill_needed,
                    on_change=set_refill)
        if not s.refill_needed:
            return
        _lbl(f"Searched within {r['scope']['km']} km of incident", TINY)
        primary, backup = r['primary'], r['backup']
        if primary:
            source_card(primary)
            if r.get('rejected_closer'):
                with _col('w-full gap-1 bg-amber-50 border border-amber-200 rounded p-2'):
                    _lbl('Closer sources not recommended', 'text-xs font-semibold text-amber-900')
                    for rej in r['rejected_closer'][:4]:
                        _lbl(f"• {name_of(rej['rec'])} ({rej['air_m'] / 1000:.2f} km): {rej.get('water_status') or 'Status not confirmed'} — {'; '.join(rej['reasons']) or 'Unavailable'}", 'text-xs text-amber-900')
            if backup:
                candidate_row(backup, f"Alternative ({backup.get('water_status') or 'Verified'})")
            nf = r.get('nearest_full')
            if primary.get('water_status') == 'LOW' and nf and nf is not backup:
                candidate_row(nf, 'Nearest FULL WATER')
            others = [c for c in r['verified'] if c is not primary and c is not backup][:3]
            if others:
                with fold('others', f'Other usable refill sources ({len(others)})'), _col('w-full gap-1 p-2'):
                    for c in others:
                        candidate_row(c)
            refill_section(r)
        else:
            with _col('w-full gap-1 border border-amber-300 bg-amber-50 rounded p-3'):
                _lbl('No operationally confirmed source found within the searched area.', 'text-sm font-bold text-amber-900')
                _lbl('Control room (101 / 112) or local fire authority must confirm an alternative refill source.', 'text-xs text-amber-900')
            for c in r.get('provisional', [])[:5]:
                candidate_row(c, 'Candidate — confirmation required')

    def show_card(title, subtitle, sections, status=None, action=None):
        card.clear()
        with card:
            title_row(title, subtitle, status)
            for head, rows in sections:
                if head:
                    _lbl(head, 'w-full text-sm font-semibold text-slate-900 pt-1 border-t border-slate-200')
                pairs(rows)
            with _row('w-full justify-end gap-2'):
                ui.button('Close', on_click=dialog.close).props('flat no-caps')
                if action:
                    ui.button(action[0], on_click=action[1]).props('unelevated no-caps color=red-9')
        dialog.open()

    def inspect_source(rec):
        try:
            a = routing.assess(rec)
            if a['status'] == 'verified' and not has_reviewed_access(a):
                a.update(status='mapped', water_status=None, unknown=['Operational confirmation required'])
            return a
        except Exception as e:
            return dict(status='mapped', water_status=None, checked=rec.get('acquisition_date'), last=None,
                        reasons=[], unknown=[f'Assessment unavailable: {e}'], point_kind='Mapped coordinates',
                        litres=None, rate_lpm=None, rate=None)

    async def open_details(sid):
        rec = await run.io_bound(s.src.get, sid)
        if not rec:
            return ui.notify('Source record not found', type='warning')
        a, c = inspect_source(rec), find(sid)
        history, notes = ([], []) if rec.get('local') or not RES.registry else await run.io_bound(RES.registry.history_for, rec)
        last = a['last'] or {}
        evidence = [('Water availability', a.get('water_status') or 'Status not confirmed'), ('Status', '; '.join(a['reasons'] or a['unknown']) or 'Official government asset'),
                    ('Managing authority', shown(rec.get('authority') or rec.get('data_provider')))] + \
                   [(label, opts.get(last.get(k), 'Not confirmed')) for k, (label, opts) in FIELDS.items()] + [
                    ('Govt updated', day(a['checked'])),
                    ('Extraction point', a['point_kind']), ('Evidence', shown(last.get('evidence') or rec.get('evidence') or last.get('note')))]
        if c and 'rt_s' in c:
            evidence += [('Tender accessibility', ACCESS_LABEL.get(c.get('road_access'), 'Unknown')),
                         ('Road estimate', f"Out {minutes(c['out_s'])}, return {minutes(c['ret_s'])}; gap {c['gap_m']:,.0f} m")]
        past = [('Note', n) for n in notes] + [(day(h['date']), f"{h['kind']}: {shown(h['value'])}") for h in history]
        show_card(name_of(rec), f"{str(rec.get('source_type') or 'source').replace('_', ' ')} · {rec['source_id']}", [
            (None, [('Location', f"{place_of(rec)} · {rec['latitude']:.5f}, {rec['longitude']:.5f}")]),
            ('Current evidence', evidence),
            ('Quantity', [('Confirmed extractable', shown(a['litres'], 'Unknown', ' L')), ('Confirmed refill rate', shown(a['rate'], 'Unknown', ' L/min'))]),
            ('History', past or [('History', 'No history recorded')]),
            ('Provenance', [(label, shown(rec.get(k))) for k, label in PROVENANCE] + [('Note', shown(last.get('note')))])],
            a['status'])

    def show_station(sid):
        """Station selection: mapped context only."""
        st = next(x for x in RES.stations if x['id'] == sid)
        show_card(st['name'], f"{st['raw'].get('taluk') or 'Belagavi'} · Official Fire Station", [
            (None, [('Address', shown(st['raw'].get('address'))), ('Authority', shown(st['raw'].get('authority'))),
                    ('Contact', station_confirmed_phone(st) or 'Confirm via 101 / 112'), ('Source', shown(st['raw'].get('source_url')))])])

    def open_status():
        g = GRAPH.graph and GRAPH.graph.stats
        road = ('Ready' if GRAPH.graph else 'Loading…' if GRAPH.loading else 'Unavailable') + (f" ({g['nodes']:,} nodes, {g['edges']:,} edges)" if g else '')
        lc = RES.store.counts() if RES.store else {'registered': 0, 'pending': 0, 'nrsd': 0, 'projects': 0, 'reviewed': 0, 'last_update': None}
        sm = RES.registry and RES.registry.summary
        mapped, ver = (sm['n'], (sm['verified'] or 0) + lc['nrsd'] + lc['reviewed']) if sm else (0, lc['nrsd'] + lc['reviewed'])
        op_st = sum(1 for x in RES.stations if station_is_operational(x))
        show_card('Dataset & Coverage Status', 'Government-listed water assets and mapped fire stations; field confirmation required', [
            ('Dataset Summary', [
                ('Listed official water assets (NRSD 2025)', f"{lc['nrsd']:,} (updated April 2025)"),
                ('Official lake projects (non-operational)', f"{lc['projects']:,}"),
                ('Official fire stations', f"{op_st} mapped ({len(RES.stations) - op_st} proposed/SEZ excluded)"),
                ('Road network status', road), ('Govt data date', 'April 2025')]),
            ('Notes', [('', p) for p in RES.problems] or [('', 'All local datasets loaded')])])

    def open_contacts():
        rows = [('National Emergency', '112'), ('Fire Emergency (KSFES)', '101')] + [
            (f"{st['name']} ({st['raw'].get('taluk') or 'Belagavi'})", tel)
            for st in RES.stations if station_is_operational(st) and (tel := station_confirmed_phone(st))]
        show_card('Emergency Contacts', 'Confirmed station numbers only; others use 101 / 112', [('Verified Helplines & Stations', rows)])

    def open_about():
        show_card('About AGNIRAKSHA', 'Team Bug Busters · TiE LEAP Belagavi', [(None, [
            ('Overview', 'Firefighting water-source discovery and accessibility system for Belagavi district.'),
            ('Routing basis', 'Uses local road topology, width/restriction checks, and verified water evidence.')])])

    async def refresh_sources(key=None, value=''):
        if key:
            s.query[key] = value or ''
        s.list_token += 1
        token, q = s.list_token, s.query
        b = await m.run_map_method('getBounds', timeout=3) if q['scope'] == 'area' else None
        bounds = [b['_southWest']['lat'], b['_northEast']['lat'], b['_southWest']['lng'], b['_northEast']['lng']] if isinstance(b, dict) and '_southWest' in b else None
        rows = await run.io_bound(s.src.search, q['text'].strip(), q['type'] or None, bounds, tuple(m.center), 500, q.get('inventory') == 'operational')
        if token != s.list_token:
            return
        for row in rows:
            a = inspect_source(row)
            row['status'], row['water_status'], row['checked'] = a['status'], a['water_status'], a['checked']
            row['access_kind'] = (a['last'] or {}).get('approach') or 'unknown'
        s.rows, s.page = [r for r in rows if (not q['water_status'] or r['water_status'] == q['water_status']) and
                          (not q.get('access') or r['access_kind'] == q['access']) and
                          (not q['authority'] or q['authority'].lower() in str(r.get('authority') or r.get('data_provider') or '').lower())], 1
        if tabs.value in ('sources', 'maps'):
            draw_water([(r, r['status']) for r in s.rows if r['status'] != 'unavailable'])
        source_list.refresh()

    @ui.refreshable
    def source_list():
        n, start = len(s.rows), (s.page - 1) * 20
        _lbl(f'{start + 1}–{min(n, start + 20)} of {n:,} sources' if n else 'No matching sources', MUTED)
        with ui.list().props('separator').classes('w-full'):
            for r in s.rows[start:start + 20]:
                ws = r.get('water_status')
                with ui.item(on_click=lambda e, sid=r['source_id']: select_source(sid)).props('dense'):
                    with ui.item_section():
                        ui.item_label(name_of(r)).classes('font-medium')
                        dt = r.get('checked') or r.get('acquisition_date') or r.get('observation_date')
                        ui.item_label(f"{r.get('authority') or place_of(r)} · Govt updated: {day(dt)}").props('caption')
                    with ui.item_section().props('side'):
                        ui.item_label(ws or 'Status not confirmed').classes('text-xs font-medium').style(f'color: {WS_COLOR.get(ws, '#64748b')}')
        if n > 20:
            ui.pagination(1, math.ceil(n / 20), direction_links=True, value=s.page, on_change=lambda e: (setattr(s, 'page', e.value), source_list.refresh())).props('max-pages=5 boundary-numbers')

    async def on_tab(value):
        if value == 'sources':
            await refresh_sources()
        elif value == 'incident':
            draw_water([(c['rec'], c['status']) for c in (s.result or {}).get('verified', []) + (s.result or {}).get('provisional', [])] if s.refill_needed else [])
            await draw_route(find(s.selected))
        elif value == 'maps':
            draw_stations()
            await refresh_sources()

    def set_map_layer(val):
        s.map_layer = val
        st_id = ((s.result or {}).get('station') or {}).get('st', {}).get('id') if s.incident else None
        draw_stations(st_id)
        rows = (((s.result or {}).get('verified', []) + (s.result or {}).get('provisional', [])) if s.refill_needed else []) if tabs.value == 'incident' and s.result else [{'rec': r, 'status': r['status']} for r in s.rows if r['status'] != 'unavailable']
        draw_water([(c['rec'], c['status']) for c in rows])

    def tog(opts, val, fn, cls=BOX):
        return ui.toggle(opts, value=val, on_change=lambda e: fn(e.value)).props('dense ' + TOGGLE).classes(cls)

    with ui.dialog() as dialog, ui.card().classes('w-full max-w-xl gap-2') as card:
        pass
    with ui.header().classes('bg-white text-slate-900 border-b border-slate-200 px-3 py-1 md:py-0 md:h-14 items-center gap-x-3 flex-wrap'):
        with _col('gap-0'):
            _lbl('AGNIRAKSHA', 'text-lg font-bold tracking-tight leading-none')
            _lbl('Team Bug Busters · Belagavi · Prototype', 'text-[10px] text-slate-500 leading-tight')
        with ui.tabs(on_change=lambda e: on_tab(e.value)).props('dense no-caps inline-label active-color=red-9 indicator-color=red-9').classes('order-last md:order-none w-full md:w-auto text-slate-700') as tabs:
            for name, label in (('incident', 'Incident'), ('sources', 'Water Resources'), ('maps', 'Maps')):
                ui.tab(name, label)
        ui.space()
        for lbl, ico, fn, props in (('Dataset & Status', 'fact_check', open_status, FLAT),
                                    ('Emergency Contacts', 'call', open_contacts, FLAT + ' color=red-9'),
                                    ('About', 'info', open_about, FLAT)):
            ui.button(lbl, icon=ico, on_click=fn).props(props)
        tog({'offline': 'Offline', 'online': 'OSM'}, 'offline', set_basemap)
    with ui.element('div').classes('w-full flex flex-col md:flex-row md:h-[calc(100vh-56px)]'):
        with ui.element('div').classes('relative w-full h-[50vh] md:h-full md:flex-1'):
            m = ui.leaflet(center=CENTER, zoom=10, options={'doubleClickZoom': False, 'preferCanvas': True, 'minZoom': 6, 'maxZoom': 18}).classes('w-full h-full')
            m.clear_layers()
            with ui.element('div').classes('absolute left-2 bottom-6 z-[1000] pointer-events-none'):
                map_key()
            basemap_note = _lbl('', 'absolute right-2 top-2 z-[1000] bg-white/95 text-xs text-slate-700 px-2 py-1 rounded border border-slate-200')
        with ui.element('div').classes('w-full md:w-[32%] md:min-w-[340px] md:max-w-[460px] md:h-full md:overflow-y-auto bg-white md:border-l border-slate-200'):
            with ui.tab_panels(tabs, value='incident', animated=False).classes('w-full'):
                with ui.tab_panel('incident').classes('p-3 gap-3'):
                    incident_view()
                with ui.tab_panel('sources').classes('p-3 gap-2'):
                    ui.input(placeholder='Search name, ID or village', on_change=lambda e: refresh_sources('text', e.value)).props('dense outlined clearable debounce=400').classes('w-full')
                    types = dict.fromkeys((RES.registry and RES.registry.types) or list(data.SURFACE_TYPES))
                    def sel(k, opts):
                        ui.select(opts, value='', on_change=lambda e: refresh_sources(k, e.value)).props('dense outlined options-dense').classes('flex-1 min-w-0')
                    with _row():
                        sel('type', {'': 'All types', **{t: t.replace('_', ' ') for t in types}})
                        sel('water_status', {'': 'All water statuses', **{w: w for w in data.WATER_STATUSES}})
                    with _row():
                        sel('access', {'': 'Any accessibility', 'none': 'Tender accessible', 'narrow': 'Narrow', 'blocked': 'Blocked', 'unknown': 'Not confirmed'})
                        sel('authority', {'': 'All authorities', 'Karnataka Minor Irrigation Department': 'Minor Irrigation Dept', 'Karnataka WRD': 'Karnataka WRD',
                                          'Karnataka Municipal Corporation': 'Municipal Corporation'})
                    tog({'all': 'All Belagavi', 'area': 'Map area'}, 'all', lambda v: refresh_sources('scope', v))
                    with fold('status_help', 'Water status guide'):
                        _lbl('FULL: Water sufficiently available · LOW: Water present, limited quantity · DRY: Confirmed no usable water', 'text-xs text-slate-600 px-3 pb-2')
                    with fold('lake_projects', f"Official lake projects ({len(RES.store.lake_projects()) if RES.store else 0}, non-operational)"):
                        for p in (RES.store.lake_projects() if RES.store else []):
                            _lbl(f"• {p['project_name']} ({p['urban_local_body']}) — {p['official_project_milestone']}", 'text-xs text-slate-700 px-3 pb-1')
                    source_list()
                with ui.tab_panel('maps').classes('p-3 gap-3'):
                    _lbl('Map Layers', 'text-base font-semibold')
                    tog({'stations': 'Fire Stations', 'water': 'Water Sources', 'both': 'Both'}, 'both', set_map_layer, 'w-full ' + BOX)
                    _lbl('Mapped stations and water candidates; confirm suitability before use.', TINY)
                    _lbl('Basemap', 'text-sm font-medium pt-2')
                    tog({'offline': 'Offline (Belagavi)', 'online': 'OpenStreetMap'}, 'offline', set_basemap, 'w-full ' + BOX)
    set_basemap('offline')
    draw_stations()
    m.on('map-click', on_click)
    m.on('map-moveend', lambda: refresh_sources() if tabs.value == 'sources' and s.query['scope'] == 'area' else None)
    ui.timer(3, lambda: s.incident and RES.store and RES.store.version != s.seen and compute())


if __name__ in {'__main__', '__mp_main__'}:
    ui.run(host=HOST, port=PORT, title='Agni Raksha', reload=False, show=False)


import os
from types import SimpleNamespace

from fastapi import Response
from nicegui import app, background_tasks, run,ui 

import data
import routing

HOST, PORT = os.environ.get('AGNI_HOST','127.0.0.1'),int(os.environ.get('AGNI_PORT','8083'))
MAX_MARKERS=int(os.environ.get('AGNI_MAX_MARKERS',100))
OSM_URL='https://tile.openstreetmap.org/{z}/{x}/{y}.png'
OSM_ATTR='&copy; <a href ="https://tile.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
WS_COLOR={'FULL': '#15803d','LOW': '#b45309', 'DRY': '#dc2626', None: '#64748b'}
COLOR={'verified':'#15803d','check':'#b45309','mapped':'#64748b','unavailable':'#6b7280'}
ACCESS_LABEL={'TENDER_ACCESSIBLE':'Tender accessible', 'NARROW': 'Narrow road','RESTRICTED': 'Restricted road', 'NEEDS_FIELD_CHECK': 'Width not recorded'}
YNU ={'yes':'Yes','no':'No','unknown':'Not confirmed'}
FIELDS={'water':('Water present',YNU),'access': ('Tender access', YNU),'permission':('Permission',YNU),
    'approach':('Approach',{'none':'No restriction reported','narrow':'Narrow','blocked':'Blocked','unknown':'Not confirmed'})}
PROVENANCE = (('data_provider', 'Provider'), ('original_record_id', 'Source reference '),('source_url', 'Source URL'), ('notes','Notes'))
STYLE = {'water':{'radius': 7,'weight':1.5, 'color': '#ffffff', 'fillOpacity': 0.95}, 
    'selection': {'radius':12,'weight':3,'color':'#0f172a','fill': False},
    'station_h1': {'radius': 14, 'weight': 3,'color':'#b91c1c', 'fillColor': '#f97316','fillOpacity': 0.85},
    'incident' : { 'radius': 9, 'weight' :3 , 'color': '#ffffff', 'fillcolor': '#dc2626', 'fillOpacity':1},
    'station_route': {'color': '#dc2626','weight':4,'dashArray':'6 6','opacity':0.85},
    'road':{'color':'#1e2939b','weight':5,'opacity':0.85},
    'return':{'color': '#7c3aed','weight':2,'dashArray':'8 8'},
    'gap':{'color':'#64748b','weight':2,'dashArray':'2 6'}}
MUTED, TINY, FLAT = 'text-sm text-slate-600', 'text-xs text-slate-500', 'flat dense no-caps'
TOGGLE, BOX = 'no-caps unelevated toggle-color=blue-grey-9 text-color=blue-grey-9', 'border border-slate-300 rounded'

RES=data.open_resources()
GRAPH = SimpleNamespace(graph=None, loading=True,ready=asyncio.Event())
CENTER = (RES.tiles.center if RES.tiles else None) or (16.158405, 74.773122)

async def startup():
    try:
        if RES.registry:
            await run.io_bound(RES.registry.summarize)
    except Exception as e:
        RES.problem.append(f'Registry summary failed: {e}')
    try:
        if RES.graph_path:
            GRAPH.graph=routing.RoadGraph(*await run.cpu_bound(routing.read_graph, RES.graph_path))
    except Exception as e:
        RES.problems.append(f'{RES.graph_path.name}: {e}')
    GRAPH.loading = False
    GRAPH.ready.set()

app.on_startup(lambda: background_tasks.create(startup(),name='load-data'))

@app.get('/tiles/{z}/{x}/{y}.png')
def tile(z: int, x: int, y: int):
    body = RES.tiles.tile(z, x, y) if RES.tiles else None
    return Response(body, media_type='image/png', headers={'Cache-Control': 'max-age=86400'}) if body \
        else Response(status_code=404)

def minutes(seconds):
    return 'Unknown' if seconds is None else '<1 min' if seconds < 30 else f'{seconds / 60:.0f} min'

def day(text):
    t= dta.parse_time(text)
    return 'Not recorded' if not t else t.astimezone().strftime('%d %b %Y, %H:%M') if 'T' in str(text) \
        else t.strftime('%d %b %Y')

def station_is_operational(st):
    rec_status=str(st['raw'].get('station_record_status') or '').lower()
    return bool(st['point']) and 'sez_govt_sanction' not in rec_status and 'proposed' not in rec_status

def station_confirmed_phone(st):
    r=st['raw']
    if r.get('operationally_verified')=='1' or (r.get('contact_crosscheck_source-url') or '').strip():
        return r.get('station_phone') or None
    return none

def name_of(rec):
    kind=str(rec.get('source_type') or 'water source').replace('_','')
    return rec.get('source_name') or f"{kind.capitalize()} {rec['source_id']}"

def place_of(rec):
    return ', '.join(str(rec[k]) for k in ('village', 'taluk') if rec.get(k)) or 'Locality not recorded'

def shown(value, missing='Not recorded', unit =' '):
    return missing if value in (None,'') else f'{value:,.0f}{unit}' if isinstance(value,float) else f'{value}{unit}'

def _lbl(text, cls=''):
    return ui.label(text).classes(cls)

def _col(cls='w-full gap-2'):
    return ui.column().classes(cls)

def _row(cls='w-full gap-2 no-wrap'):
    returnui.row().classes(cls)

def title_row(title, subtitle, status=None, ws=None):
    with _row('w-full items-start justify-between no-wrap'):
        with _col('gap-0 min-2-0'):
            -lbl(title, 'text-lg font-semibold leading-snug')
            _lbl(subtitle,MUTED)
        if ws in WS_COLOR or status:
            col= WS_COLOR.get(ws, COLOR.get(status, '#64748b'))
            txt=f'{ws} WATER' if ws in WS_COLOR else 'status not confired'
            with _row('items-center gap-1 no-wrap shrink-0'):
                ui.icon('circle', size='10px', color=col)
                _lbl(txt, 'text-xs font-semibold').style(f'color: {col}')

def pairs(rows):
    with ui.grid(columns='auto 1fr').classes('w-full gap-x-4 gap-y-1 text-sm'):
        for key, value in rows:
            _lbl(key, 'text-slate-500')
            _lbl(str(value), 'break-words min-w-0')

def warnings(c):
    notes =[] if c['status'] == 'verified' else list(c['reasons'] or c['unknown'])
    ram= c.get('road_access')
    if ra in ('NARROW', 'RESTRICTED','NEEDS_FIELD_CHECK'):
        notes.append({'NARROW': 'Road on route is narrow', 'RESTRICTED': 'Route has size/weight limits or private access', 'NEEDS_FIELD_CHECK': 'Road width not recorded in graph'}[ra])
    elif c.get('limits'):
            notes.append('Route has recorded size/weight limits of private access')
    if c.get('gap_m',0) > 50:
            notes.append(f"Access point {c['gap_m']:,.of} m from the mapped road (straight line)")
    if c.get('short'):
            notes.append(f"confirmed {c['litres']:,.0f} L is less than the required volume ")
    return notes

@ui.page('/',title='Agni Raksha')
def index():
    ui.query('.nicegui-content').classes('p-0 gap-0')
    ui.query('body').classes('bg-slate-100')
    s = SimpleNamespace(src=data.Sources(RES.registry, RES.store), incident=None, result=None,busy=False, token=0, selected = None, litres=None , base=None, layers={} , hits={}, water=[], route = None, top=None, open={}, rows=[], page=1, list_token=0, refill_needed=True, seen=RES.store and RES.store.version, inc_lat=None, inc_lon=None, map_layer='both', basemap='offline', query={'text': '','type': '','water_status': '','authority': '',  'scope': 'all'})
    def clear(*kinds):
        for k in kinds:
            [m.remove_layer(1) for l in s.layers.pop(k, [])]
            s.hits.pop(k, None)

    def draw(kind,shape,where,style,key=None):
        base = {'interactive': False} if shape == ' circleMarker' else {'bubblingMouseEvents': False}
        s.layers.setdefault(kind, []).append((*where, key))


    def set_basemap(mode):
        s.basemap = mode
        if s.base:
            m.remove_layer(s.base)
        t, s.base = RES.tiles, None
        if mode == 'omline':
            s.base = m.tile_layer(url_template=OSM_URL, options={'maxZoom': 19, 'attribution': OSM_ATTR})
        elif t:
            s.base=m.tile_layer(url_template='/tiles/{z}/{x}/{y}.png', options={'minzoom': t.minzoom, 'maxNativeZoom' : t.maxzoom, 'maxZoom':18, 'attribution' : t.attribution, **({'bounds': t.bounds} if t.bounds else [])})
            note='OpenStreetMap (best effort), Switch to Offline if tiles fail.' if mode == 'omline' else '' if t else 'No offline basemap: belagavi_offline_map/.mbtiles missing'
            basemap_note.set_text(note)
            basemap_note.set_visibility(bool(note))

    def draw_water(items=None):
        if items is not None:
            clear('water')
            s.water = items[:MAX_MARKERS] if s.map_layer in ('water','both') else{}
            for rec, status in s.water:
                draw('water','circleMaker',[rec['latitude'], rec['longitude']], STYLE['selection'])
            map_key.refresh()

    async def draw_route(c=None):
        clear('route')
        inc, legs , fit_pts = list(s.incident or ()), [], ([list(s.incident)] if s.incident else [])
        st = (s.result or {}).get('station')
        if st and st.get('st') and st['st'].get('point'):
            fit_pts.append(list(st['st']['point']))
        if inc and st and st.get('path'):
            st_p=await run.io_bound(routing.shape_path, st['path'])
            legs.append((st_p, 'station_route'))
        if inc and c and s.refill_needed:
            fit_pts.append(list(c['point']))
            if c.get('out_path'):
                out_p, ret_p=await run.io_bound(routing.shape_trip, c)
                legs += [([inc, out_p[0]], 'gap'), ([out_p[-1], list(c['point'])], 'gap'), (out_p, 'road'),(ret_p, 'return')]
        for path, style in legs:
            draw('route','polyline',path,STYLE[style])
        s.route=bool(legs)
        if len(fit_pts) >=2:
            m.run_map_method ('fitBounds',[fit_pts, {'padding':[40,40],'maxZoom': 14}])
        map_key.refresh()
    def draw_stations(highlight_id=None):
        clear('stations')
        if s.map_layer in ('stations','both') or highlight_id:
            for st in (x for x in RES.stations if station_is_operational(x)):
                is_hl = bool(highlight_id and st['id'] == highlight_id)
                if not is_hl and s.map_layer not in ('stations', 'both'):
                    continue
                if is_hl:
                    draw('stations', 'circleMarker', list(st['point']), Style['station_hl'])
                s.layers.setdefault('stations', []).append(
                    m.marker(latlng=st['point'], options={'interactive': False, 'keyboard':False,
                    'alt': 'Nearest fire station' if is_hl else 'Official fire station'})) 
                s.hits.setdefault('stations',[]).append((*st['point'], st['id']))
        map_key.refresh()

    def hit(lat, lon, zoom):
        def pixel(la, lo):
            sc = 256 * 2 ** zoom
            return (lo+180)/360*sc, (1 -math.asinh(math.tan(math.radians(la)))/math.pi)/2*sc
        x,y = pixel(lat,lon)
        best, gap = None, 14.0
        for kind in ('incident', 'water', 'stations'):
            for hlat, hlon, key in s.hits.get(kind, []):
                hx,hy = pixel(hlat, hlon)
                if (d := math.hypot(hx - x,hy - (20 if kind == 'stations' else 0) -y))<gap:
                    best, gap = (kind, key), d
        return best

    @ui.refreshable
    def map_key():
        hl_st = bool((ss.result or {}).get('stations'))
        items = ([('#dc2626', 'circle', 'Incident')] if s.incident else []) + ([('#1d4ed8', 'circle', 'Verified usable water source')] if s.water else[]) +\
            ([('#ea580c', 'place', 'Nearest fire station')] if hl_st else []) + \
            ([('#2a81cb', 'place', 'Official Fire Station')] if s.layers.get('stations') else []) + \
            ([('#dc2626', 'horizontal_rule', 'Station routine'),('#1e293b', 'horizontal_rules', 'water path out'), ('37C3AED',
            'more_horiz', 'Return path'), ('#64748b','more_horiz', 'Off-road gap')] if s.route else[])   
        with _row('bg-white/95 border border-slate-200 rounded px-2 py-1 gap-x-3 text -xs test-slate-700') as key_row:
            key_row.set_visibility(bool(items))
            for color, iron , text in items:
                with row('Items-center gap-1 no-wrap'):
                    ui.icon(icon,size='14px',color=color)
                    _lbl(text)
            
    def candidates():
        return sum(((s.result or {}).get(k)or [] for k in ('verified', 'proviional','excluded')),[])
    
    def find(sid): return next ((c for c in candidates() if c['id'] == sid), None)

    async def on_click(e):
        lat,lon = (e.args.get('lating') or {}).get('lat'),(e.args.get('lating') or {}).get('lng')
        if lat is None or lon is None: return
        found=hit(lat,lon,e.args,get('zoom',m.zoom))
        if found and found[0] == 'water': await select_source(found[1])
        elif found and found[0] == 'stations': show_station(found[1])
        elif not found and tabs.value =='incident': await place_incident(lat,lon)
    async def place_incident(lat, lon):
        s.incident, s.selected, s.result = (lat, lon), None, None
        s.inc_lat, s.inc_lon = round(lat, 6), round(lon, 6)
        clear('incident')
        draw('incident', 'circleMarker', list(s.incident), STYLE['incident'], 'incident')
        incident_view.refresh()
        await draw_route()
        await compute()

    async def submit_coords():
        pt = data.valid_point(s.inc_lat, s.inc_lon)
        if not pt:
            return ui.notify('Enter valid WGS84 latitude (-90..90) and longitude (-180..180)', type='warning')
        m.set_center(pt)
        m.set_zoom(max(m.zoom, 13))
        await place_incident(*pt)

    async def use_gps():
        try:
            pos = await ui.run_javascript(
                'new Promise((res, rej) => navigator.geolocation ? navigator.geolocation.getCurrentPosition('
                'p => res([p.coords.latitude, p.coords.longitude]), e => rej(e.message), {timeout: 8000}) : rej("GPS unavailable"))', timeout=10)
            if isinstance(pos, list) and len(pos) == 2:
                s.inc_lat, s.inc_lon = round(pos[0], 6), round(pos[1], 6)
                await submit_coords()
        except Exception as e:
            ui.notify(f'GPS capture unavailable: {e}', type='warning')

    async def compute():
        """Recompute the shortlist; the old result is hidden meanwhile and discarded if superseded."""
        if not s.incident:
            return
        s.token += 1
        token, s.busy, s.seen = s.token, True, RES.store and RES.store.version
        incident_view.refresh()
        if GRAPH.loading:
            await GRAPH.ready.wait()
        try:
            result = await run.io_bound(routing.recommend, s.src, GRAPH.graph, *s.incident, RES.stations, s.litres)
        except Exception as e:
            result = {'error': f'Calculation failed: {e}'}
        if token != s.token:
            return
        s.busy, s.result = False, result
        first = result.get('primary')
        s.selected = first['id'] if first and (not find(s.selected) or first['id'] != s.top) else (s.selected if find(s.selected) else None)
        s.top = first and first['id']
        st_id = ((result.get('station') or {}).get('st') or {}).get('id')
        draw_stations(st_id)
        if tabs.value != 'sources':
            draw_water([(c['rec'], c['status']) for c in result.get('verified', [])] if s.refill_needed else [])
        await draw_route(find(s.selected))
        incident_view.refresh()

    async def select_source(sid):
        s.selected = sid
        draw_water()
        if tabs.value == 'incident' and find(sid):
            await draw_route(find(sid))
            incident_view.refresh()
        else:
            await open_details(sid)

    def reset():
        s.token += 1
        s.incident = s.result = s.selected = s.route = s.top = s.inc_lat = s.inc_lon = None
        s.busy, s.water = False, []
        clear('incident', 'route', 'selection', 'water')
        draw_stations(None)
        map_key.refresh()
        incident_view.refresh()

    async def set_litres(e):
        s.litres = e.value if e.value and e.value > 0 else None
        await compute()

    def fold(key, title):
        return ui.expansion(title, value=s.open.get(key, False), on_value_change=lambda e: s.open.__setitem__(key, e.value)).props('dense').classes('w-full border border-slate-200 rounded text-sm')

    def source_card(c):
        ws = c.get('water_status')
        with _col('w-full gap-1 border border-slate-200 rounded p-3' + (' ring-2 ring-slate-800' if c['id'] == s.selected else '')):
            _lbl('Recommended nearest water source', 'text-xs font-semibold uppercase tracking-wide text-slate-500')
            title_row(name_of(c['rec']), f"{str(c['rec'].get('source_type') or '').replace('_', ' ')} · {place_of(c['rec'])}", c['status'], ws=ws)
            with _row('items-baseline gap-2'):
                if 'rt_s' in c:
                    _lbl(f"{c['out_m'] / 1000:.2f} km", 'text-2xl font-semibold')
                    _lbl(f"road ({c['air_m'] / 1000:.2f} km air · {minutes(c['rt_s'])} round trip, est.)", MUTED)
                else:
                    _lbl(f"{c['air_m'] / 1000:.2f} km", 'text-2xl font-semibold')
                    _lbl('(straight-line distance; road route unavailable)', MUTED)
            if ws == 'LOW':
                _lbl('Limited water available — additional refill time or an alternative source may be required.', 'text-xs font-medium text-orange-700 bg-orange-50 border border-orange-200 rounded px-2 py-1')
            _lbl(f"Access: {ACCESS_LABEL.get(c.get('road_access'), c['point_kind'])} · Govt updated: {day(c['checked'])}", MUTED)
            if 'rt_s' in c:
                _lbl(f"Out {minutes(c['out_s'])} · {c['out_m'] / 1000:.1f} km   Return {minutes(c['ret_s'])} · {c['ret_m'] / 1000:.1f} km", 'text-sm')
            for note in warnings(c):
                _lbl(note, 'text-sm text-amber-800')
            ui.button('View details', on_click=lambda: open_details(c['id'])).props(FLAT + ' align=left')

    def candidate_row(c, title=None):
        border = 'border-slate-800 bg-slate-50' if c['id'] == s.selected else 'border-slate-200'
        with ui.item(on_click=lambda: select_source(c['id'])).props('dense').classes(f'w-full border rounded {border}'):
            with ui.item_section().props('avatar').classes('min-w-0 pr-2'):
                ui.icon('circle', size='12px', color=WS_COLOR.get(c.get('water_status'), COLOR[c['status']]))
            with ui.item_section():
                ui.item_label((f'{title}: ' if title else '') + name_of(c['rec'])).classes('font-medium')
                ui.item_label(f"{c.get('water_status') or 'Not confirmed'} WATER · {c['air_m'] / 1000:.2f} km · " + ('; '.join(warnings(c)[:2]) or f"Updated {day(c['checked'])}")).props('caption')
            with ui.item_section().props('side'):
                ui.item_label(minutes(c['rt_s']) if 'rt_s' in c else f"{c['air_m'] / 1000:.1f} km air").classes('text-sm font-semibold text-slate-900')
                ui.button(icon='info').props('flat round dense size=sm').on('click.stop', lambda: open_details(c['id']))

    def refill_section(r):
        c = next((x for x in (find(s.selected), r['primary']) if x and 'rt_s' in x), None)
        with fold('refill', 'Refill estimate'), _col('w-full gap-2 px-3 pb-3'):
            ui.number('Required litres', value=s.litres, min=0, step=500, on_change=set_litres).props('dense outlined debounce=800').classes('w-full')
            if not c:
                return _lbl('Select a source with a computed route.', MUTED)
            est, mins = routing.refill(c, s.litres, s.est_rate), lambda v: 'Unknown' if v is None else f'{v:.0f} min'
            pairs([('Source', name_of(c['rec'])), ('Outbound', mins(est['out'])), ('Refill', mins(est['fill'])), ('Return', mins(est['ret'])), ('Total', mins(est['total']))])

    @ui.refreshable
    def incident_view():
        _lbl('Report Fire Incident', 'text-base font-semibold text-slate-900')
        _lbl('Enter coordinates, use GPS, or click directly on the map.', TINY)
        with _row():
            ui.number('Latitude', value=s.inc_lat, format='%.6f', on_change=lambda e: setattr(s, 'inc_lat', e.value)).props('dense outlined').classes('flex-1')
            ui.number('Longitude', value=s.inc_lon, format='%.6f', on_change=lambda e: setattr(s, 'inc_lon', e.value)).props('dense outlined').classes('flex-1')
        ui.button('Use My Location', icon='my_location', on_click=use_gps).props('outline no-caps dense').classes('w-full')
        ui.button('Submit Incident', icon='local_fire_department', on_click=submit_coords).props('unelevated no-caps color=red-9').classes('w-full min-h-10 font-semibold')
        if not s.incident:
            return
        with _row('w-full items-center justify-between pt-2 border-t border-slate-200'):
            _lbl(f'Incident: {s.incident[0]:.5f}, {s.incident[1]:.5f}', 'text-sm font-semibold text-slate-900')
            ui.button('Clear', icon='restart_alt', on_click=reset).props(FLAT)
        r = s.result
        if s.busy or r is None:
            with _row('items-center gap-2 text-slate-600'):
                ui.spinner(size='sm')
                _lbl('Loading road network…' if GRAPH.loading else 'Finding usable water sources…')
            return
        if r.get('error') and not r.get('verified') and not r.get('station'):
            return _lbl(r['error'], 'text-sm font-medium text-red-800')
        if r.get('road_warning'):
            with _col('w-full gap-1 bg-amber-50 border border-amber-200 rounded p-2'):
                _lbl(r['road_warning'], 'text-xs font-medium text-amber-900')
        st = r.get('station')
        with _col('w-full gap-1 border border-red-200 bg-red-50/50 rounded p-3'):
            _lbl('NEAREST FIRE STATION (DISPATCH)', 'text-xs font-bold uppercase tracking-wide text-red-900')
            if st:
                st_tel = station_confirmed_phone(st['st'])
                _lbl(st['st']['name'], 'text-base font-semibold text-slate-900')
                if st.get('m') is not None:
                    _lbl(f"Road distance: {st['m'] / 1000:.1f} km · Estimated travel: {minutes(st['s'])}", 'text-sm text-slate-800')
                else:
                    _lbl(f"Straight-line distance: {st['air_m'] / 1000:.1f} km · Road route unavailable", 'text-sm text-slate-800')
                _lbl(f"Contact: {st_tel or '101 / 112 (Fire Control Room)'}", 'text-sm font-medium text-slate-900')
                _lbl('Crew dispatches from station using onboard tender water first.', TINY)
                ui.button('Station details', on_click=lambda: show_station(st['st']['id'])).props(FLAT + ' align=left')
            else:
                _lbl(f'No operational station mapped within {routing.SEARCH_S / 60:.0f} min search. Call 101 / 112.', 'text-sm text-red-900')
        ui.checkbox('Additional water / tender refill needed', value=s.refill_needed,
                    on_change=lambda e: (setattr(s, 'refill_needed', e.value),
                                         draw_water([(c['rec'], c['status']) for c in r.get('verified', [])] if e.value else []),
                                         incident_view.refresh()))
        if not s.refill_needed:
            return
        _lbl(f"Searched within {r['scope']['km']} km of incident", TINY)
        primary, backup = r['primary'], r['backup']
        if primary:
            source_card(primary)
            if r.get('rejected_closer'):
                with _col('w-full gap-1 bg-amber-50 border border-amber-200 rounded p-2'):
                    _lbl('Closer sources not recommended', 'text-xs font-semibold text-amber-900')
                    for rej in r['rejected_closer'][:4]:
                        _lbl(f"• {name_of(rej['rec'])} ({rej['air_m'] / 1000:.2f} km): {rej.get('water_status') or 'Status not confirmed'} — {'; '.join(rej['reasons']) or 'Unavailable'}", 'text-xs text-amber-900')
            if backup:
                candidate_row(backup, f"Alternative ({backup.get('water_status') or 'Verified'})")
            nf = r.get('nearest_full')
            if primary.get('water_status') == 'LOW' and nf and nf is not backup:
                candidate_row(nf, 'Nearest FULL WATER')
            others = [c for c in r['verified'] if c is not primary and c is not backup][:3]
            if others:
                with fold('others', f'Other usable refill sources ({len(others)})'), _col('w-full gap-1 p-2'):
                    for c in others:
                        candidate_row(c)
            refill_section(r)
        else:
            with _col('w-full gap-1 border border-amber-300 bg-amber-50 rounded p-3'):
                _lbl('No suitable verified water source found within the searched area.', 'text-sm font-bold text-amber-900')
                _lbl('Control room (101 / 112) or local fire authority must confirm an alternative refill source.', 'text-xs text-amber-900')

    def show_card(title, subtitle, sections, status=None, action=None):
        card.clear()
        with card:
            title_row(title, subtitle, status)
            for head, rows in sections:
                if head:
                    _lbl(head, 'w-full text-sm font-semibold text-slate-900 pt-1 border-t border-slate-200')
                pairs(rows)
            with _row('w-full justify-end gap-2'):
                ui.button('Close', on_click=dialog.close).props('flat no-caps')
                if action:
                    ui.button(action[0], on_click=action[1]).props('unelevated no-caps color=red-9')
        dialog.open()

    async def open_details(sid):
        rec = await run.io_bound(s.src.get, sid)
        if not rec:
            return ui.notify('Source record not found', type='warning')
        a, c = routing.assess(rec), find(sid)
        history, notes = ([], []) if rec.get('local') or not RES.registry else await run.io_bound(RES.registry.history_for, rec)
        last = a['last'] or {}
        evidence = [('Water availability', a.get('water_status') or 'Status not confirmed'), ('Status', '; '.join(a['reasons'] or a['unknown']) or 'Official government asset'),
                    ('Managing authority', shown(rec.get('authority') or rec.get('data_provider')))] + \
                   [(label, opts.get(last.get(k), 'Not confirmed')) for k, (label, opts) in FIELDS.items()] + [
                    ('Govt updated', day(a['checked'])),
                    ('Extraction point', a['point_kind']), ('Evidence', shown(last.get('evidence') or rec.get('evidence') or last.get('note')))]
        if c and 'rt_s' in c:
            evidence += [('Tender accessibility', ACCESS_LABEL.get(c.get('road_access'), 'Unknown')),
                         ('Road estimate', f"Out {minutes(c['out_s'])}, return {minutes(c['ret_s'])}; gap {c['gap_m']:,.0f} m")]
        past = [('Note', n) for n in notes] + [(day(h['date']), f"{h['kind']}: {shown(h['value'])}") for h in history]
        show_card(name_of(rec), f"{str(rec.get('source_type') or 'source').replace('_', ' ')} · {rec['source_id']}", [
            (None, [('Location', f"{place_of(rec)} · {rec['latitude']:.5f}, {rec['longitude']:.5f}")]),
            ('Current evidence', evidence),
            ('Quantity', [('Confirmed extractable', shown(a['litres'], 'Unknown', ' L')), ('Confirmed refill rate', shown(a['rate'], 'Unknown', ' L/min'))]),
            ('History', past or [('History', 'No history recorded')]),
            ('Provenance', [(label, shown(rec.get(k))) for k, label in PROVENANCE] + [('Note', shown(last.get('note')))])],
            a['status'])

    def show_station(sid):
        """Station selection: mapped context only."""
        st = next(x for x in RES.stations if x['id'] == sid)
        show_card(st['name'], f"{st['raw'].get('taluk') or 'Belagavi'} · Official Fire Station", [
            (None, [('Address', shown(st['raw'].get('address'))), ('Authority', shown(st['raw'].get('authority'))),
                    ('Contact', station_confirmed_phone(st) or 'Confirm via 101 / 112'), ('Source', shown(st['raw'].get('source_url')))])])

    def open_status():
        g = GRAPH.graph and GRAPH.graph.stats
        road = ('Ready' if GRAPH.graph else 'Loading…' if GRAPH.loading else 'Unavailable') + (f" ({g['nodes']:,} nodes, {g['edges']:,} edges)" if g else '')
        lc = RES.store.counts() if RES.store else {'registered': 0, 'pending': 0, 'nrsd': 0, 'projects': 0, 'reviewed': 0, 'last_update': None}
        sm = RES.registry and RES.registry.summary
        mapped, ver = (sm['n'], (sm['verified'] or 0) + lc['nrsd'] + lc['reviewed']) if sm else (0, lc['nrsd'] + lc['reviewed'])
        op_st = sum(1 for x in RES.stations if station_is_operational(x))
        show_card('Dataset & Coverage Status', 'Official government-verified water assets (NRSD 2025) and operational fire stations', [
            ('Dataset Summary', [
                ('Verified official water assets (NRSD 2025)', f"{lc['nrsd']:,} (updated April 2025)"),
                ('Official lake projects (non-operational)', f"{lc['projects']:,}"),
                ('Official fire stations', f"{op_st} mapped ({len(RES.stations) - op_st} proposed/SEZ excluded)"),
                ('Road network status', road), ('Govt data date', 'April 2025')]),
            ('Notes', [('', p) for p in RES.problems] or [('', 'All local datasets loaded')])])

    def open_contacts():
        rows = [('National Emergency', '112'), ('Fire Emergency (KSFES)', '101')] + [
            (f"{st['name']} ({st['raw'].get('taluk') or 'Belagavi'})", tel)
            for st in RES.stations if station_is_operational(st) and (tel := station_confirmed_phone(st))]
        show_card('Emergency Contacts', 'Confirmed station numbers only; others use 101 / 112', [('Verified Helplines & Stations', rows)])

    def open_about():
        show_card('About AGNIRAKSHA', 'Team Bug Busters · TiE LEAP Belagavi', [(None, [
            ('Overview', 'Firefighting water-source discovery and accessibility system for Belagavi district.'),
            ('Routing basis', 'Uses local road topology, width/restriction checks, and verified water evidence.')])])

    async def refresh_sources(key=None, value=''):
        if key:
            s.query[key] = value or ''
        s.list_token += 1
        token, q = s.list_token, s.query
        b = await m.run_map_method('getBounds', timeout=3) if q['scope'] == 'area' else None
        bounds = [b['_southWest']['lat'], b['_northEast']['lat'], b['_southWest']['lng'], b['_northEast']['lng']] if isinstance(b, dict) and '_southWest' in b else None
        rows = await run.io_bound(s.src.search, q['text'].strip(), q['type'] or None, bounds, tuple(m.center), 500, q['inventory'] == 'operational')
        if token != s.list_token:
            return
        for row in rows:
            a = routing.assess(row)
            row['status'], row['water_status'], row['checked'] = a['status'], a['water_status'], a['checked']
            row['access_kind'] = (a['last'] or {}).get('approach') or 'unknown'
        s.rows, s.page = [r for r in rows if (not q['water_status'] or r['water_status'] == q['water_status']) and
                          (not q.get('access') or r['access_kind'] == q['access']) and
                          (not q['authority'] or q['authority'].lower() in str(r.get('authority') or r.get('data_provider') or '').lower())], 1
        if tabs.value in ('sources', 'maps'):
            draw_water([(r, r['status']) for r in s.rows if r['status'] == 'verified'])
        source_list.refresh()

    @ui.refreshable
    def source_list():
        n, start = len(s.rows), (s.page - 1) * 20
        _lbl(f'{start + 1}–{min(n, start + 20)} of {n:,} sources' if n else 'No matching sources', MUTED)
        with ui.list().props('separator').classes('w-full'):
            for r in s.rows[start:start + 20]:
                ws = r.get('water_status')
                with ui.item(on_click=lambda r=r: select_source(r['source_id'])).props('dense'):
                    with ui.item_section():
                        ui.item_label(name_of(r)).classes('font-medium')
                        dt = r.get('checked') or r.get('acquisition_date') or r.get('observation_date')
                        ui.item_label(f"{r.get('authority') or place_of(r)} · Govt updated: {day(dt)}").props('caption')
                    with ui.item_section().props('side'):
                        ui.item_label(ws or 'Status not confirmed').classes('text-xs font-medium').style(f'color: {WS_COLOR[ws]}')
        if n > 20:
            ui.pagination(1, math.ceil(n / 20), direction_links=True, value=s.page, on_change=lambda e: (setattr(s, 'page', e.value), source_list.refresh())).props('max-pages=5 boundary-numbers')

    async def on_tab(value):
        if value == 'sources':
            await refresh_sources()
        elif value == 'incident':
            draw_water([(c['rec'], c['status']) for c in (s.result or {}).get('verified', [])] if s.refill_needed else [])
            await draw_route(find(s.selected))
        elif value == 'maps':
            draw_stations()
            await refresh_sources()

    def set_map_layer(val):
        s.map_layer = val
        st_id = ((s.result or {}).get('station') or {}).get('st', {}).get('id') if s.incident else None
        draw_stations(st_id)
        rows = (s.result or {}).get('verified', []) if tabs.value == 'incident' and s.result else [{'rec': r, 'status': r['status']} for r in s.rows if r['status'] == 'verified']
        draw_water([(c['rec'], c['status']) for c in rows])

    def tog(opts, val, fn, cls=BOX):
        return ui.toggle(opts, value=val, on_change=lambda e: fn(e.value)).props('dense ' + TOGGLE).classes(cls)

    with ui.dialog() as dialog, ui.card().classes('w-full max-w-xl gap-2') as card:
        pass
    with ui.header().classes('bg-white text-slate-900 border-b border-slate-200 px-3 py-1 md:py-0 md:h-14 items-center gap-x-3 flex-wrap'):
        with _col('gap-0'):
            _lbl('AGNIRAKSHA', 'text-lg font-bold tracking-tight leading-none')
            _lbl('Team Bug Busters · Belagavi', 'text-[10px] text-slate-500 leading-tight')
        with ui.tabs(on_change=lambda e: on_tab(e.value)).props('dense no-caps inline-label active-color=red-9 indicator-color=red-9').classes('order-last md:order-none w-full md:w-auto text-slate-700') as tabs:
            for name, label in (('incident', 'Incident'), ('sources', 'Water Resources'), ('maps', 'Maps')):
                ui.tab(name, label)
        ui.space()
        for lbl, ico, fn, props in (('Dataset & Status', 'fact_check', open_status, FLAT),
                                    ('Emergency Contacts', 'call', open_contacts, FLAT + ' color=red-9'),
                                    ('About', 'info', open_about, FLAT)):
            ui.button(lbl, icon=ico, on_click=fn).props(props)
        tog({'offline': 'Offline', 'online': 'OSM'}, 'offline', set_basemap)
    with ui.element('div').classes('w-full flex flex-col md:flex-row md:h-[calc(100vh-56px)]'):
        with ui.element('div').classes('relative w-full h-[50vh] md:h-full md:flex-1'):
            m = ui.leaflet(center=CENTER, zoom=10, options={'doubleClickZoom': False, 'preferCanvas': True, 'minZoom': 6, 'maxZoom': 18}).classes('w-full h-full')
            m.clear_layers()
            with ui.element('div').classes('absolute left-2 bottom-6 z-[1000] pointer-events-none'):
                map_key()
            basemap_note = _lbl('', 'absolute right-2 top-2 z-[1000] bg-white/95 text-xs text-slate-700 px-2 py-1 rounded border border-slate-200')
        with ui.element('div').classes('w-full md:w-[32%] md:min-w-[340px] md:max-w-[460px] md:h-full md:overflow-y-auto bg-white md:border-l border-slate-200'):
            with ui.tab_panels(tabs, value='incident', animated=False).classes('w-full'):
                with ui.tab_panel('incident').classes('p-3 gap-3'):
                    incident_view()
                with ui.tab_panel('sources').classes('p-3 gap-2'):
                    ui.input(placeholder='Search name, ID or village', on_change=lambda e: refresh_sources('text', e.value)).props('dense outlined clearable debounce=400').classes('w-full')
                    types = dict.fromkeys((RES.registry and RES.registry.types) or list(data.SURFACE_TYPES))
                    def sel(k, opts):
                        ui.select(opts, value='', on_change=lambda e: refresh_sources(k, e.value)).props('dense outlined options-dense').classes('flex-1 min-w-0')
                    with _row():
                        sel('type', {'': 'All types', **{t: t.replace('_', ' ') for t in types}})
                        sel('water_status', {'': 'All water statuses', **{w: w for w in data.WATER_STATUSES}})
                    with _row():
                        sel('access', {'': 'Any accessibility', 'none': 'Tender accessible', 'narrow': 'Narrow', 'blocked': 'Blocked', 'unknown': 'Not confirmed'})
                        sel('authority', {'': 'All authorities', 'Karnataka Minor Irrigation Department': 'Minor Irrigation Dept', 'Karnataka WRD': 'Karnataka WRD',
                                          'Karnataka Municipal Corporation': 'Municipal Corporation'})
                    tog({'all': 'All Belagavi', 'area': 'Map area'}, 'all', lambda v: refresh_sources('scope', v))
                    with fold('status_help', 'Water status guide'):
                        _lbl('FULL: Water sufficiently available · LOW: Water present, limited quantity · DRY: Confirmed no usable water', 'text-xs text-slate-600 px-3 pb-2')
                    with fold('lake_projects', f"Official lake projects ({len(RES.store.lake_projects()) if RES.store else 0}, non-operational)"):
                        for p in (RES.store.lake_projects() if RES.store else []):
                            _lbl(f"• {p['project_name']} ({p['urban_local_body']}) — {p['official_project_milestone']}", 'text-xs text-slate-700 px-3 pb-1')
                    source_list()
                with ui.tab_panel('maps').classes('p-3 gap-3'):
                    _lbl('Map Layers', 'text-base font-semibold')
                    tog({'stations': 'Fire Stations', 'water': 'Water Sources', 'both': 'Both'}, 'both', set_map_layer, 'w-full ' + BOX)
                    _lbl('Shows official mapped fire stations and confirmed usable water refill sources.', TINY)
                    _lbl('Basemap', 'text-sm font-medium pt-2')
                    tog({'offline': 'Offline (Belagavi)', 'online': 'OpenStreetMap'}, 'offline', set_basemap, 'w-full ' + BOX)
    set_basemap('offline')
    draw_stations()
    m.on('map-click', on_click)
    m.on('map-moveend', lambda: refresh_sources() if tabs.value == 'sources' and s.query['scope'] == 'area' else None)
    ui.timer(3, lambda: s.incident and RES.store and RES.store.version != s.seen and compute())


if __name__ in {'__main__', '__mp_main__'}:
    ui.run(host=HOST, port=PORT, title='Agni Raksha', reload=False, show=False)

