import asyncio
import math
import os
from types import SimpleNamespace
from fastapi import Response
from nicegui import app, background_tasks, run,ui 
import data 
import demo
import routing
HOST, PORT = os.environ.get('AGNI_HOST','127.0.0.1'),int(os.environ.get('AGNI_PORT','8080'))
MAX_ARKERS=int(os.environ.get('AGNI_MAX_MARKERS',100))
OSM_URL='https://tile.openstreetmap.org/{z}/{x}/{y}.png'
OSM_ATTR='&copy; <a href ="https://tile.openstreetmap.org/copyright">OpenStreetMap</a>contributors'
COLOR={'verified':'#15803d','check':'#b45309','mapped':'#1d4ed8','unavailable':'#6b7280'}
LABEL={'verified':'Verified','check':'Check needed','mapped':'Mapped,unverified','unavailable':'Unavailable'}
YNU ={'yes':'Yes','no':'No','unknown':'Unknown'}
FIELDS={'water':('Water present',YNU),'access':('Tender access', YNU),'permission':('Permission',YNU),
    'approach':('Approach',{'none':'No restriction reported','narrow':'Narrow','blocked':'Blocked','unknown':'Unknown'})}
INDICATORS = (('historical_water_occurrence_pct','Water occurrence %'),('jrc_occurance_pct','JRC occurrence %'),('jrc_seasonality_months','Seasonality,months'),('seasonal_reliability','Seasonal reliability'),('summer_reliability','Summer reliability')('drying_frequency_pct','drying frequency %'))
PROVENANCE = (('data_provider','Provider'),('original_record_id','Source reference'),('source_url','Source URL'),('data_Licence','Licence'),('acquisition_date','Date date'),('publication_date','Published'),('confidence_class','Quality class'),('data-quality','Data quality'),('notes','Notes'))