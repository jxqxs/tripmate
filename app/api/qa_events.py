"""只读运行时事件。默认关闭，不含登录材料。"""
import os

from fastapi import APIRouter, Request

from app.qa_events import last_seq, read_since

router = APIRouter(prefix="/api/v1")


@router.get("/qa/events")
def get_events(request: Request, since: int = 0):
    if str(os.environ.get("TM_QA_EVENTS") or "") != "1":
        return {"items": [], "seq": 0, "enabled": False}
    items = read_since(since)
    return {"items": items, "seq": last_seq(), "enabled": True}
