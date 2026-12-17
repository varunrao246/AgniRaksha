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
