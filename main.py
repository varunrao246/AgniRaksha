import asyncio
import math
import os
from types import SimpleNamespace
from fastapi import Response
from nicegui import app, background_tasks, run, ui
import data
import routing
HOST, PORT = os.environ.get('AGNI_HOST', '127.0.0.1'), int(os.environ.get('AGNI_PORT', '8080'))
MAX_MARKERS = int(os.environ.get('AGNI_MAX_MARKERS', '100'))
OSM_URL = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
OSM_ATTR = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
WS_COLOR = {'FULL': '#15803d', 'LOW': '#b45309', 'DRY': '#dc2626', None: '#64748b'}
COLOR = {'verified': '#1d4ed8', 'check': '#b45309', 'mapped': '#64748b', 'unavailable': '#6b7280'}
ACCESS_LABEL = {'TENDER_ACCESSIBLE': 'Tender accessible', 'NARROW': 'Narrow road',
                'RESTRICTED': 'Restricted road', 'NEEDS_FIELD_CHECK': 'Width not recorded'}
YNU = {'yes': 'Yes', 'no': 'No', 'unknown': 'Not confirmed'}
FIELDS = {'water': ('Water present', YNU), 'access': ('Tender access', YNU), 'permission': ('Permission', YNU),
          'approach': ('Approach', {'none': 'No restriction reported', 'narrow': 'Narrow', 'blocked': 'Blocked', 'unknown': 'Not confirmed'})}
PROVENANCE = (('data_provider', 'Provider'), ('original_record_id', 'Source reference'), ('source_url', 'Source URL'), ('notes', 'Notes'))
