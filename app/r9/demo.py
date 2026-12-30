"""Entirely fictional data. No live POI, maps, retrieval, LLM, browser or write operations."""
from datetime import datetime, timedelta
from .recommend import Scope, Preference, Leg, Stop, Query, recommend
import json


def sample():
    t = datetime.fromisoformat('2026-10-04T19:00:00+08:00')
    me = Scope('qa', 'trip-1')
    prefs = [Preference('p1',me,'walk_max_min',20,1,True),
             Preference('p2',me,'interest','红砖老建筑',2,True)]
    query = Query(me,t,t+timedelta(minutes=90),'riverside','station',15)
    def place(i, name, tags, first, second, stay):
        return Stop(i,name,tags,stay,
                    Leg(query.origin,i,first*60,'ok',t,'to-'+i,'fixture'),
                    Leg(i,query.destination,second*60,'ok',t,'from-'+i,'fixture'))
    stops = [place('a','河岸老仓库',('红砖老建筑',),12,11,30),
             place('b','车站旧楼',('红砖老建筑',),7,8,30),
             place('c','江畔看台',('江景',),4,5,30),
             place('d','钟楼展馆',('红砖老建筑',),8,8,60)]
    return dict(query=query,retrieved=prefs,current_versions={'p1':1,'p2':2},candidates=stops,
                as_of=t,ttl=timedelta(minutes=10))


if __name__=='__main__':
    print(json.dumps(recommend(**sample()),ensure_ascii=False,indent=2))
