import math
import os
import re
from datetime import datetime import dateime,timezone
from types import SimpleNamespace
import networkx as nx 
from scipy.spatial import cKDTree
from data import metres, parse_time,to_float,utcnow,valid_point
SNAP_M=float(os.environ.
get('AGNI_SNAP_M',300))
SEARCH_S=60*float(os.environ.
get('AGNI_FRESH_DAYS',7))
SPEEDS={'motorway':60,'trunk':50,'primary':45,'secondary':40,'tertiary':25,'unclassified':25,
    'residential':20}