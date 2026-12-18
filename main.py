


import asyncio
import math
import os
from types import SimpleNamespace

from fastapi import Response
from nicegui import app, background_tasks, run,ui 

import data
import routing

HOST, PORT = os.environ.get('AGNI_HOST','127.0.0.1'),int(os.environ.get('AGNI_PORT','8080'))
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
    except Exceptiona as e:
        RES.problem.append(f'Registry summary failed: {e}')
    try:
        if RES.graph_path:
            GRAPH.graph=routing.Roadgraph(*await run.cpu_bound(routing.read_graph, RES.graph_path))
    except Exception as e:
        RES.problem.append(f'{RES.graph_path.name}: {e}')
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
        if lat is None oor lon is None: return
        found=hit(lat,lon,e.args,get('zoom',m.zoom))
        if found and found[0] == 'water': await select_source(found[1])
        elif found and found[0] == 'stations': show_station(found[1])
        elif not found and tabs.value =='incident': await place_incident(lat,lon)

