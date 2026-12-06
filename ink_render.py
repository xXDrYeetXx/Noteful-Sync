"""Vector ink rendering for Noteful Sync."""
import math
import fitz
import numpy as np
from scipy.interpolate import PchipInterpolator

def render_ink(page, pts, width, ink=(0,0,0), batch=None):
    """Smooth the stored centerline with shape-preserving cubic vector paths.

    No reference PDF is used. Noteful's exact filled-outline algorithm remains
    unknown, so this reconstructs constant-radius ink from the original points.
    """
    if not math.isfinite(width) or width <= 0:
        raise ValueError('Invalid stored pen width')
    p=np.array([(pt.x,pt.y) for pt in pts])
    s=np.r_[0,np.cumsum(np.linalg.norm(np.diff(p,axis=0),axis=1))]
    keep=np.r_[True,np.diff(s)>1e-5]; p=p[keep]; s=s[keep]
    shape = batch if batch is not None else page.new_shape()
    if len(p)==1:
        shape.draw_circle(fitz.Point(*p[0]),width/2)
        shape.finish(color=None,fill=ink)
    elif len(p)<4:
        shape.draw_polyline([fitz.Point(*v) for v in p])
        shape.finish(color=ink,width=width,lineCap=1,lineJoin=1,closePath=False)
    else:
        d=PchipInterpolator(s,p,axis=0).derivative()(s)
        h=np.diff(s)[:,None]
        c1=p[:-1]+d[:-1]*h/3
        c2=p[1:]-d[1:]*h/3
        for a,b,c,e in zip(p[:-1],c1,c2,p[1:]):
            shape.draw_bezier(*(fitz.Point(*v) for v in (a,b,c,e)))
        shape.finish(color=ink,width=width,lineCap=1,lineJoin=1,closePath=False)
    if batch is None:
        shape.commit(overlay=True)

