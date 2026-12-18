"""Render RoomPilot's 170-second technical walkthrough on macOS.

Install pillow, numpy, imageio-ffmpeg and resvg-py for the renderer. The separate
project .venv contains the app. Run python scripts/render_demo.py --preview,
then python scripts/render_demo.py --reuse-run. No live accounts or remote APIs.
Optional reviewed, publishable transcripts go in data/demo_evidence.json.
All scratch files and the throwaway test database stay under data/video/.
"""
import argparse
import concurrent.futures
import functools
import io
import json
import math
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parents[1]
TEMP=ROOT/'data/video'
TEMP.mkdir(parents=True, exist_ok=True)
sys.path.insert(0,str(TEMP/'deps'))
import imageio_ffmpeg
import numpy as np
import resvg_py
from PIL import Image, ImageDraw, ImageFont, ImageOps
from demo_assets.score import score

W,H,FPS = 1600,900,24
DUR = (7.5,10,12.5,10,12.5,12.5,12.5,12.5,12.5,10,10,10,10,17.5,10)
assert sum(DUR)==170
FF = imageio_ffmpeg.get_ffmpeg_exe()
WEB=(ROOT/'web/index.html').read_text()
ZONE=ZoneInfo('America/Los_Angeles')
NAVY='#0D1F3F'
DARK='#0A1936'
BLUE='#2659F4'
AQUA='#6AF2CE'
SKY='#C7DBFF'
MUTED='#526681'
INK='#112641'
RED='#C3443B'
GREEN='#007F63'
PAPER='#F4F7FF'
LIGHT='#E6EEFF'
SAGE='#DFF8EF'
ROSE='#FFE8E2'
WHITE='#FFFFFF'
MONO='mono'
BOLD='bold'
DEMI='demi'
FONTDIR=Path('/System/Library/Fonts')
FONT={MONO:('Menlo.ttc',1),'medium':('Avenir Next.ttc',5),DEMI:('Avenir Next.ttc',2),
      BOLD:('Avenir Next.ttc',0),'heavy':('Avenir Next.ttc',8),'ko':('AppleSDGothicNeo.ttc',4)}
NAMES=['Negotiate','Search','Compare','Schedule','Book','Translate','Summarize','Budget','Notify','Verify']
ICONS=['chat','search','compare','calendar','door','globe','note','wallet','bell','verified']
cache=functools.lru_cache
def ease(x):
    return 1-(1-min(max(x,0),1))**3
def phase(t,start=0,d=.56):
    return ease((t-start)/d)
def fade(t,start=0,d=.5,offset=25):
    return (1-phase(t,start,d))*offset

@cache(256)
def font(size,weight):
    path,idx=FONT[weight]
    return ImageFont.truetype(str(FONTDIR/path),size,index=idx)

def auto(s,weight):
    return 'ko' if re.search('[가-힣]',s) else weight

@cache(3072)
def width(s,size,weight):
    return int(font(size,auto(s,weight)).getlength(s)+.99)

@cache(2304)
def label(s,size,c,weight):
    f=font(size,auto(s,weight))
    x1,y1,x2,y2=f.getbbox(s)
    img=Image.new('RGBA',(max(1,x2-x1+4),max(1,y2-y1+4)))
    ImageDraw.Draw(img).text((2-x1,2-y1),s,font=f,fill=c)
    return img

def wrap(s,size,weight,lim,lines):
    out=[]
    for word in str(s).replace('\n',' ').split():
        if width(word,size,weight)>lim:
            frag=''
            for ch in word:
                if width(frag+ch,size,weight)>lim:
                    out.append(frag)
                    frag=''
                frag+=ch
            out.append(frag)
        elif out and width(out[-1]+' '+word,size,weight)<=lim:
            out[-1]+=' '+word
        else:
            out.append(word)
        if len(out)>lines:
            out=out[:lines]
            while width(out[-1]+'…',size,weight)>lim:
                out[-1]=out[-1][:-1]
            out[-1]+='…'
            break
    return out

@cache(128)
def glyph(name,c,sz):
    if name=='logo':
        svg='<svg viewBox="0 0 36 36"><rect width="36" height="36" rx="11" fill="'+c+'"/><path d="M5 17 30 6 19 31l-3-11z" fill="white"/><path d="M16 20 30 6 13 19l-1 7Z" fill="#a1bfff"/></svg>'
    else:
        raw=re.search('<symbol id="'+name+'"[^>]*>(.*?)</symbol>',WEB,re.S)[1]
        svg=f'<svg viewBox="0 0 24 24" fill="none" stroke="{c}" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">{raw}</svg>'
    return svgimg(svg,sz)
def svgimg(svg,sz):
    svg=svg.replace('<svg ','<svg xmlns="http://www.w3.org/2000/svg" ',1)
    return Image.open(io.BytesIO(resvg_py.svg_to_bytes(svg_string=svg,width=sz,skip_system_fonts=True))).convert('RGBA')
@cache(1)
def bay():
    svg=re.search('<svg class="bay".*?</svg>',WEB,re.S)[0]
    return svgimg(svg,1840)

@cache(2)
def background(dark):
    a,b,c=((12,28,59),(13,31,64),(21,52,108)) if dark else ((248,251,255),(240,245,255),(221,233,255))
    y,x=np.mgrid[0:H,0:W].astype(np.float32)
    hot=np.exp(-(((x-1410)/650)**2+((y-260)/630)**2))
    vals=np.zeros((H,W,3),np.uint8)
    for k in range(3):
        vals[:,:,k]=a[k]+(b[k]-a[k])*y/H+(c[k]-a[k])*hot
    return Image.fromarray(vals)

class Canvas:
    def __init__(self,dark=False):
        self.im=background(dark).copy()
        self.d=ImageDraw.Draw(self.im)
        self.dark=dark
        self.fg=WHITE if dark else INK
        self.sub=SKY if dark else MUTED
        self.accent=AQUA if dark else BLUE
    def box(self,x,y,w,h,fill,r=22,line=None,thick=1):
        self.d.rounded_rectangle((round(x),round(y),round(x+w),round(y+h)),r,fill=fill,outline=line,width=thick)
    def line(self,x,y,u,v,c,w=2):
        self.d.line((x,y,u,v),fill=c,width=w)
    def dot(self,x,y,r,c):
        self.d.ellipse((x-r,y-r,x+r,y+r),fill=c)
    def text(self,x,y,s,size=30,c=None,w=DEMI,a='l',lim=None):
        if not s: return
        s=str(s)
        if lim:
            while width(s,size,w)>lim and size>14:
                size-=1
        img=label(s,size,c or self.fg,w)
        self.im.paste(img,(round(x-2-(img.width-4)*{'l':0,'m':.5,'r':1}[a]),round(y-img.height/2)),img)
    def body(self,x,y,s,size,lim,lines,c=None,w=DEMI,spacing=1.36):
        for i,line in enumerate(wrap(s,size,w,lim,lines)):
            self.text(x,y+i*size*spacing,line,size,c,w,lim=lim)
    def icon(self,x,y,name,sz=34,c=BLUE):
        o=glyph(name,c,sz)
        self.im.paste(o,(round(x-sz/2),round(y-sz/2)),o)
    def chip(self,x,y,s,c=BLUE,bg=LIGHT,size=21):
        w=width(s,size,MONO)+38
        self.box(x,y-22,w,44,bg,22)
        self.text(x+19,y,s,size,c,MONO)
    def panel(self,x,y,w,h,bg=WHITE,r=28):
        if not self.dark:
            self.box(x,y+7,w,h,'#DEE7F9',r)
        self.box(x,y,w,h,bg,r)
    def header(self,title,group,t):
        self.icon(94,63,'logo',52,BLUE)
        self.text(136,64,'RoomPilot',34,self.fg,BOLD)
        self.line(340,43,340,82,'#3C5681' if self.dark else '#B7C8E6',2)
        self.text(370,63,group.upper(),22,self.accent,MONO)
        self.text(1525,64,'SIMULATED VENUE    /    USD',20,self.sub,MONO,'r')
        self.text(71,169+fade(t),title,61,self.fg,BOLD,lim=1460)
    def footer(self,s,t,lines):
        self.box(0,776,W,124,DARK,0)
        k=min(len(lines)-1,int(t*len(lines)/DUR[s]))
        self.text(72,831,lines[k],32,WHITE,DEMI,lim=1330)
        self.text(1528,833,f'{s+1:02} / {len(DUR):02}',20,SKY,MONO,'r')
        self.box(0,891,W,9,'#22385D',0)
        self.box(0,891,(sum(DUR[:s])+t)/sum(DUR)*W,9,AQUA,0)
    def city(self,t):
        src=bay()
        x=round(42+110*math.sin(t*.085))
        self.im.paste(src,(0-x,900-src.height))
        for i in range(6):
            # White, slowly drifting reflections above the waterline.
            x=600+((i*141+17*t)%650)
            y=788+i*11
            self.line(x,y,x+26,y,'#BCEDF7',2)

def cash(cents):
    return f'${cents/100:,.2f}'.removesuffix('.00')

def stored_prompt(d):
    return d['prompt']

def setup():
    global RUN,DATA,EVIDENCE,SHOT
    RUN=json.loads((TEMP/'run.json').read_text())
    DATA=RUN['details']
    path=ROOT/'data/demo_evidence.json'
    EVIDENCE=json.loads(path.read_text()) if path.exists() else {}
    for k,fields in [('asi',('question','answer')),('partners',('name','creator','reply'))]:
        for row in EVIDENCE.get(k,[]):
            for f in fields:
                if not isinstance(row[f],str) or not row[f].strip():
                    raise ValueError(f'Unverified blank field {f}')
                if re.search(r'(?i)(?:sk-[A-Za-z0-9]{12,}|bearer |[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}|approval_id|AP[0-9a-f]{24})',row[f]):
                    raise ValueError('Redact sensitive content in the reviewed evidence first.')
    shot=TEMP/'asi.png'
    SHOT=ImageOps.contain(Image.open(shot).convert('RGB'),(1448,484)) if shot.is_file() else None

def opening(c,s,t):
    c.city(t)
    c.icon(110,80,'logo',64,BLUE)
    c.text(160,80,'RoomPilot',44,INK,BOLD)
    c.text(1520,78,'SAN FRANCISCO    /    FETCH.AI uAGENTS',22,MUTED,MONO,'r')
    if not s:
        c.text(78,213+fade(t), 'The room costs $115.',77,INK,BOLD)
        c.text(78,319+fade(t,.7), 'Your limit is $100.',80,BLUE,BOLD)
        if t>1.9:
            c.chip(1061,262+fade(t,1.9),'THE CHALLENGE',BLUE,WHITE,20)
            c.text(1064,329+fade(t,2.1),'Can ten agents close the gap?',29,INK,DEMI,lim=455)
    else:
        c.text(78,195+fade(t),'A $100 room. One approval.',72,INK,BOLD)
        closing = 'Try “@roompilot-book demo” in ASI:One.' if reviewed() else 'Send “demo” to RoomPilot’s booking agent.'
        c.text(78,296+fade(t,.65),closing,41,BLUE,BOLD)
        c.text(79,367,'Built by the RoomPilot team    /    Simulated bookings and payments',25,MUTED,DEMI)
    c.box(0,891,W,9,'#22385D',0)
    c.box(0,891,(sum(DUR[:s])+t)/sum(DUR)*W,9,AQUA,0)

def input_scene(c,s,t):
    c.header('Start with one message.', 'Booking request',t)
    c.panel(71,241,1456,492,WHITE)
    c.icon(155,324,'chat',48,BLUE)
    c.text(206,326,'Recorded input  /  Agent Chat Protocol',27,BLUE,BOLD)
    prompt=stored_prompt(RUN)
    head,tail=prompt.split(' for 4 ',1)
    tail='for 4 '+tail
    n=max(0,int((t-.35)*28))
    c.text(126,432,head[:n],51,INK,BOLD,lim=1345)
    c.text(126,506,tail[:max(n-len(head),0)],51,INK,BOLD,lim=1345)
    for i,(key,label_) in enumerate([('calendar','Next Friday'),('people','4 people'),('time','2 hours'),('wallet','$100 total')]):
        if t>3.55+i*.69:
            y=635+fade(t,3.55+i*.69)
            x=125+i*331
            c.box(x,y-42,309,85,LIGHT,18)
            c.icon(x+46,y,key,32,BLUE)
            c.text(x+82,y,label_,29,INK,BOLD)
    c.footer(s,t,['A small team needs a meeting space in San Francisco.','This replay uses real local agent messages and a simulated venue.'])

def routing(c,s,t):
    c.header('One coordinator, nine specialists.', 'Fetch.ai uAgents',t)
    X,Y=796,482
    coords=[(232,285),(232,419),(232,553),(232,687),(1368,285),(1368,419),(1368,553),(1368,687),(797,694)]
    order=[4,2,6,3,8,1,10,7,9]
    for j,(x,y) in enumerate(coords):
        if t<.15+j*.18: continue
        c.line(X,Y,x,y,'#355584',4)
        f=((t-.15-j*.18)*.62)%2
        f=1-abs(1-f)
        c.dot(X+(x-X)*f,Y+(y-Y)*f,6,AQUA)
    for j,((x,y),i) in enumerate(zip(coords,order)):
        if t<.15+j*.18: continue
        y+=fade(t,.15+j*.18)
        c.box(x-162,y-47,324,94,'#183764',21,'#37578C',2)
        c.icon(x-114,y,ICONS[i-1],37,AQUA)
        c.text(x-75,y,NAMES[i-1],28,WHITE,BOLD)
        c.text(x+137,y,str(i).zfill(2),20,SKY,MONO,'r')
    c.box(X-181,Y-104,362,208,BLUE,38)
    c.icon(X,Y-52,'logo',62,BLUE)
    c.text(X,Y+11,'Booking',41,WHITE,BOLD,'m')
    c.text(X,Y+63,'AGENT  05',22,WHITE,MONO,'m')
    if t>3:
        c.text(X,292+fade(t,3),'10 unique addresses',32,AQUA,BOLD,'m')
    c.footer(s,t,['Each service has its own address and can answer a direct request.','Booking routes the requests and checks who sent each reply.','The same agents handle individual tasks and the full reservation.'])

def calendar(c,s,t):
    c.header('When can all four people meet?', '01  /  Schedule', t)
    cal=RUN['calendar']
    picked=DATA['S01']['slots'][0]
    dt=lambda stamp:datetime.fromisoformat(stamp).astimezone(ZONE)
    start,end=dt(picked['start']),dt(picked['end'])
    c.panel(71,242,1456,486)
    c.text(118,296,start.strftime('%A, %b %d'),29,INK,BOLD)
    c.text(1489,294,'SAN FRANCISCO   /   '+start.tzname(),20,MUTED,MONO,'r')
    at=lambda h: 384+(h-12)*174
    for h in range(12,19):
        c.text(at(h),367,f'{h:02}:00',23,MUTED,MONO,'m')
        c.line(at(h),400,at(h),631,'#E1E8F6',2)
    for i,(free,) in enumerate(cal['free']):
        y=424+i*59
        c.text(118,y,f'Attendee {i+1}',24,MUTED,DEMI)
        a,b=dt(free['start']).hour,dt(free['end']).hour
        w=(at(b)-at(a))*phase(t,.58*i+.3,1)
        if w>0: c.box(at(a),y-17,w,34,'#B9CEFD',11)
        if t>3.6:
            c.box(at(start.hour),y-17,(at(end.hour)-at(start.hour))*phase(t,3.6,.8),34,BLUE,10)
    if t>4.2:
        c.text((at(start.hour)+at(end.hour))/2,677+fade(t,4.2),f'{start:%H:%M} – {end:%H:%M}  ·  120 minutes',27,BLUE,BOLD,'m')
    c.footer(s,t,['The scheduler intersects four sample calendars.','Only one two-hour window works for everyone. Search gets that window.'])

def compare(c,s,t):
    c.header('The hourly price hides a fee.', '02–04  /  Search, translate, compare',t)
    for i,room in enumerate(DATA['S02']['candidates']):
        if t<.22+.84*i: continue
        y=235+fade(t,.22+.84*i)
        x=72+740*i
        c.panel(x,y,715,351)
        c.text(x+43,y+59,'Room '+room['resource_id'],36,INK,BOLD)
        c.chip(x+486,y+58,'4 SEATS',BLUE,LIGHT,20)
        c.text(x+44,y+132,('$55 × 2 hours  +  $5 fee' if i==0 else '$120 flat rate  +  $0 fee'),30,MUTED)
        if t>2.5+i*.54:
            v=DATA['S04']['ranking'][i]['total_minor']
            c.text(x+42,y+249+fade(t,2.5+i*.54),cash(v),82,INK,BOLD)
            c.chip(x+372,y+252,f'{cash(v-10000)} OVER BUDGET',RED,ROSE,19)
    if t>5.3:
        y=673+fade(t,5.3)
        c.icon(104,y,'globe',41,BLUE)
        c.text(150,y,'Free cancellation until 24 hours before start.',28,INK,DEMI)
        c.icon(899,y,'arrow',36,BLUE)
        c.text(972,y,DATA['S03']['translated_text'],31,BLUE,DEMI,lim=540)
    c.footer(s,t,['Search finds two rooms. Comparison converts both rates to totals.','Both exceed $100. Room A is the better starting point.','The translator preserves the 24-hour cancellation deadline in Korean.'])

def negotiate(c,s,t):
    c.header('How low does the rent need to go?', '05–07  /  Budget and negotiation',t)
    c.text(74,277,'Total limit',28,SKY)
    c.text(74,371,'$100',94,WHITE,BOLD)
    if t>.8:
        c.line(76,452,561,452,'#365781')
        c.text(74,509,'Fixed fee',30,SKY)
        c.text(559,509,'− $5',34,WHITE,BOLD,'r')
    if t>1.8:
        c.text(74,612,'Rent ceiling',31,SKY)
        c.text(562,612+fade(t,1.8),cash(DATA['S05']['max_base_minor']),56,AQUA,BOLD,'r')
    cards=[(3.2,'ROOMPILOT',DATA['S06']['history'][0],BLUE,WHITE),
           (5.6,'VENUE SIMULATOR',DATA['S06']['history'][1],WHITE,INK),
           (8.1,'BUDGET CHECK',f"{cash(DATA['S07']['total_minor'])} total  ·  {DATA['S07']['decision']}",AQUA,NAVY)]
    for i,(when,title,msg,bg,fg) in enumerate(cards):
        if t<when: continue
        y=236+171*i+fade(t,when)
        x=674+(92 if i!=1 else 0)
        c.box(x,y,758,149,bg,25)
        c.text(x+34,y+42,title,20,fg,MONO)
        c.text(x+34,y+99,msg,31,fg,BOLD,lim=690)
    c.footer(s,t,['Subtract the mandatory fee before negotiating. That leaves $95 for rent.','The agent offers $90 for the full two hours. The venue counters at $95.','With the fee included, the price is $100. The team saves $15.'])

def approval(c,s,t):
    c.header('The decision stays with the team.', '08–10  /  Verify and approve',t)
    c.panel(72,244,880,487)
    c.text(118,301,'Room A   /   San Francisco',33,INK,BOLD)
    c.text(118,365,'Next Friday, 14:00–16:00 Pacific   ·   4 people',27,MUTED)
    c.line(119,414,888,414,'#D8E3F3')
    for i,(name,value) in enumerate([('Rent','$95'),('Fee and tax','$5 + $0'),('Total','$100')]):
        c.text(118,465+i*58,name,29,INK if i==2 else MUTED)
        c.text(892,465+i*58,value,36 if i==2 else 29,BLUE if i==2 else INK,BOLD,'r')
    c.text(118,666,'Free cancellation until 24 hours before start.',26,MUTED)
    for i,field in enumerate(['8 quote checks passed','Hold requires approval','5 minutes to decide' if t<8.45 else 'Decision recorded']):
        if t<.85+i*1.1:continue
        y=304+i*81+fade(t,.85+i*1.1)
        c.dot(1031,y,20,GREEN)
        c.icon(1031,y,'check',25,WHITE)
        c.text(1074,y,field,30,INK,BOLD)
    if t>4.2:
        c.text(1010,557,'BOOKING STATE',21,MUTED,MONO)
        approved=t>=8.45
        c.box(1008,604,518,98,GREEN if approved else BLUE,21)
        c.text(1267,653,'APPROVED' if approved else RUN['before'],31,WHITE,MONO,'m')
    c.footer(s,t,['The verifier checks the quote before asking for permission.','The request pauses here. The team can decline or let the quote expire.','For this run, we sent the exact approval command in the same chat.'])

def receipt(c,s,t):
    c.header('A receipt must match the quote.', '11–18  /  Confirm and notify',t)
    steps=[('11','Hold $100'),('12','Read the supplier receipt'),('13','Check every quoted field'),
           ('14','Commit the test budget'),('15','Confirm the booking'),('16–18','Summarize and notify')]
    for i,(num,label_) in enumerate(steps):
        y=282+i*80
        done=t>.45+i*.99
        if i<5:c.line(98,y,98,y+80,'#C4D5F6',4)
        c.dot(98,y,20,GREEN if done else '#CCDAF1')
        if done:c.icon(98,y,'check',26,WHITE)
        c.text(141,y,num,22,MUTED,MONO)
        c.text(245,y,label_,29,INK if done else '#75869D',BOLD if done else DEMI)
    if t>2.6:
        y=236+fade(t,2.6)
        c.panel(810,y,715,492,NAVY)
        c.text(855,y+62,'RECEIPT  /  ROOM A',21,SKY,MONO)
        c.text(855,y+162,'$100',82,WHITE,BOLD)
        c.icon(1431,y+155,'verified',74,AQUA)
        c.text(855,y+245,RUN['receipt']['provider_ref'],31,WHITE,MONO)
        if t>4.5:
            c.text(855,y+314,RUN['receipt']['state'],30,AQUA,MONO)
        if t>6.3:
            c.line(855,y+364,1477,y+364,'#455C86')
            c.icon(876,y+424,'bell',39,AQUA)
            c.text(917,y+424,'Chat delivery acknowledged',30,WHITE,BOLD)
    c.footer(s,t,['Approval creates a temporary hold. The supplier then returns a receipt.','The verifier checks the receipt before the budget agent commits the amount.','The coordinator sends a summary and records the chat acknowledgment.'])

def lost(c,s,t):
    c.header('What if the venue stops responding?', 'Failure test  1', t)
    d=RUN['lost']
    for i,(x,name,status,detail,color) in enumerate([
        (74,'Approval attempts','2','Same request ID',SKY),
        (570,'Supplier response',d['state'],'Budget held', '#FFBE92'),
        (1066,'Status lookup',d['after'],'Same operation ID',AQUA)]):
        when=[.4,2.5,6.3][i]
        if t<when:continue
        y=264+fade(t,when)
        c.box(x,y,455,288,'#153464',26,'#3B5686',2)
        c.text(x+33,y+58,name,30,WHITE,DEMI)
        c.text(x+31,y+146,status,53 if i else 80,color,MONO if i else BOLD,lim=382)
        c.text(x+33,y+234,detail,25,SKY)
    if t>7.2:
        y=646+fade(t,7.2)
        c.box(74,y-54,1447,108,AQUA,22)
        c.icon(141,y,'verified',46,NAVY)
        c.text(195,y,f"{d['provider_count']} supplier reservation on record",35,NAVY,BOLD)
        c.text(1469,y,d['ref'],28,NAVY,MONO,'r')
    c.footer(s,t,['We submitted the same approval twice and dropped the supplier reply.','An unknown result keeps the budget on hold while we check the original request.','The lookup recovered the confirmation. Only one reservation was created.'])

def mismatch(c,s,t):
    c.header('A $5 discrepancy changes the outcome.', 'Failure tests  2 and 3', t)
    for i,(title,sub,explain,flag) in enumerate([
        ('Before submission','Price changed','Release the hold. Skip submission.',RUN['price_change']['hold_state']),
        ('After submission','Receipt changed','Keep the hold. Pause settlement.',RUN['mismatch']['state'])]):
        when=.25+4*i
        if t<when:continue
        x=73+742*i
        y=245+fade(t,when)
        c.panel(x,y,714,470)
        c.text(x+40,y+59,title,27,MUTED)
        c.text(x+40,y+136,sub,45,INK,BOLD)
        if t>when+.85:
            if i==0:
                c.text(x+40,y+222,f"{RUN['price_change']['provider_count']} supplier reservations",33,BLUE,BOLD)
            else:
                c.text(x+40,y+222,'Approved $100',30,INK,DEMI)
                c.icon(x+316,y+222,'arrow',33,RED)
                c.text(x+361,y+222,'Billed '+cash(RUN['mismatch']['amount']),30,RED,BOLD)
        if t>when+1.72:
            c.text(x+40,y+309,explain,28,MUTED,DEMI,lim=633)
            c.chip(x+40,y+394,flag,GREEN if i==0 else RED,SAGE if i==0 else ROSE,24)
    c.footer(s,t,['A price change before submission cancels the attempt and frees the budget.','A higher receipt after submission requires review. No success alert is sent.'])

def lab(c,s,t):
    c.header('Ask a specialist directly.', 'Standalone agent tests', t)
    c.text(152,267,'AGENT',21,MUTED,MONO)
    c.text(459,267,'CHAT INPUT',21,MUTED,MONO)
    c.text(1031,267,'RECORDED REPLY',21,MUTED,MONO)
    for i,r in enumerate(RUN['lab']):
        when=.4+2.47*i
        if t<when:continue
        y=364+i*143+fade(t,when)
        idx=int(r['agent'])-1
        c.panel(74,y-59,1450,118)
        c.icon(146,y,ICONS[idx],44,BLUE)
        c.text(211,y,NAMES[idx],31,INK,BOLD)
        c.text(462,y,r['prompt'],29,INK,DEMI)
        if t>when+.69:
            c.icon(977,y,'arrow',37,BLUE)
            c.text(1031,y,r['response'],30,RED if i==2 else GREEN,DEMI,lim=441)
    c.footer(s,t,['The budget agent finds $5 left over. The translator returns the Korean refund term.','The verifier flags a $105 quote whose components add up to $100.'])

def transcript(c,s,t):
    rows=EVIDENCE.get('asi',[])
    if SHOT is not None:
        c.header('A conversation in ASI:One.', 'Recorded app view',t)
        c.box(66,228,1468,510,WHITE,24)
        c.im.paste(SHOT,((W-SHOT.width)//2,484-SHOT.height//2))
        c.footer(s,t,['This is a captured ASI:One conversation with RoomPilot.','The room and the payment are simulated throughout the demo.'])
        return
    if rows:
        group='ASI:One  /  Transcript excerpt'
        title='What came back from ASI:One?'
        foot=['These are excerpts from the recorded exchange, formatted for this film.',
              'The reservation, venue and USD charges are simulated.']
    else:
        group='Local chat  /  Transcript excerpt'
        title='From request to confirmation.'
        rows=[dict(question=stored_prompt(RUN),answer=RUN['receipt']['summary'])]
        foot=['This transcript comes from our local Agent Chat Protocol run.','The reply preserves the room, time, price and confirmation number.']
    c.header(title,group,t)
    rows=rows[:2]
    k=min(len(rows)-1,int(t*len(rows)/DUR[s]))
    q=rows[k]['question']
    a=rows[k]['answer']
    offset=t-k*DUR[s]/len(rows)
    c.text(74,281+fade(offset),'REQUEST',22,SKY,MONO)
    c.body(362,282+fade(offset),q,35,1141,3,WHITE,DEMI)
    if offset>1.45:
        y=427+fade(offset,1.45)
        c.box(72,y,1455,302,'#153362',26)
        c.text(107,y+62,'REPLY',23,AQUA,MONO)
        if not EVIDENCE.get('asi'):
            for i,row in enumerate(a.splitlines()):
                c.text(362,y+61+i*80,row,38,WHITE,DEMI,lim=1090)
        else:
            c.body(362,y+57,a,33,1115,5,WHITE,DEMI)
    c.footer(s,t,foot)

def partners(c,s,t):
    rows=EVIDENCE.get('partners',[])[:3]
    if rows:
        c.header('Contributions from other builders.', 'Partner responses  /  Excerpts',t)
        height=486//len(rows)
        for i,r in enumerate(rows):
            when=.3+i*2
            if t<when:continue
            y=234+i*height+fade(t,when)
            c.panel(73,y,1452,height-12)
            c.text(115,y+height*.33,r['name'],32,BLUE,BOLD,lim=464)
            c.text(115,y+height*.65,'by '+r['creator'],25,MUTED,DEMI,lim=464)
            lines=min(5,(height-42)//37)
            message=wrap(r['reply'],27,DEMI,830,lines)
            c.body(633,y+(height-12)/2-18.3*(len(message)-1),r['reply'],27,830,lines,INK)
        c.footer(s,t,['These excerpts credit the builders behind each external response.',
                      'The booking coordinator checks the approved price independently.'])
    else:
        c.header('Follow the complete run.', 'Local execution log',t)
        for i,r in enumerate(RUN['steps']):
            x=73+(i//6)*490
            y=274+(i%6)*80
            active=t>=.23+i*.44
            c.box(x,y-31,465,64,WHITE if active else '#E2E9F8',15)
            if active:
                c.text(x+23,y,r['step_id'],22,BLUE,MONO)
                c.text(x+99,y,r['action'],25,INK,DEMI)
                c.dot(x+423,y,17,GREEN)
                c.icon(x+423,y,'check',23,WHITE)
        c.footer(s,t,['These 18 steps come from one successful local booking run.',
                      'Step 09 creates the approval request. Step 10 records the decision.',
                      'The final message only follows a verified receipt and settlement.'])

def integrations(c,s,t):
    c.header('Where can other teams plug in?', 'Local data imports',t)
    for i,(title,detail,output,key) in enumerate([
            ('Calendar','Free time for each attendee','Shared windows','calendar'),
            ('Room listings','Capacity, fees and rates','Ranked options','search'),
            ('Document text','Extracted booking terms','Summary','note')]):
        when=.25+i*2.1
        if t<when:continue
        y=312+i*151+fade(t,when)
        c.panel(73,y-62,905,126)
        c.icon(132,y,key,45,BLUE)
        c.text(194,y,title,31,INK,BOLD,lim=289)
        c.text(499,y,detail,27,MUTED,DEMI)
        if t>when+.8:
            c.icon(1038,y,'arrow',42,BLUE)
            c.box(1100,y-62,424,126,NAVY,26)
            c.text(1312,y,output,31,WHITE,BOLD,'m')
    c.footer(s,t,['RoomPilot accepts three kinds of structured JSON exports.',
                  'The analysis keeps each creator name and asset ID alongside the results.',
                  'Imports are read-only. They cannot authorize a reservation or a charge.'])

def reviewed():
    return EVIDENCE.get('format')=='reviewed-asi-trials' and len(EVIDENCE.get('asi',[]))==2 and len(EVIDENCE.get('partners',[]))==2 and SHOT is None

def public_chat(c,s,t):
    first=s==11
    item=EVIDENCE['asi'][0 if first else 1]
    title='A second run, this time in ASI:One.' if first else 'Approval in the same ASI:One chat.'
    c.header(title, 'ASI:One  /  Translated chat excerpt', t)
    c.text(77,279,'REQUEST',22,SKY,MONO)
    c.body(352,280,item['question'][:max(0,int((t-.32)*47))],35,1140,3,WHITE,DEMI)
    if t>=2.5:
        y=406+fade(t,2.5)
        c.box(72,y,1455,304,'#153362',26)
        c.text(113,y+66,'AGENT REPLY',22,AQUA,MONO)
        for i,part in enumerate(item['answer'].splitlines()):
            when=2.5+i*.73
            if t>when:
                c.text(352,y+68+i*82+fade(t,when),part,35 if i else 37,
                       AQUA if i==0 else WHITE, BOLD if i==0 else DEMI,lim=1100)
    c.footer(s,t,(['This separate ASI:One web chat used the public booking agent.',
                   'The agent returned a $100 quote and waited for approval.',
                   'These chat excerpts are translated from Korean. The venue is simulated.']
                  if first else ['We approved the quote using its request and approval IDs.',
                                  'RoomPilot returned a confirmation number and the cancellation deadline.',
                                  'The confirmation also included a redacted schedule and a weather observation.']))

def library_view(c,s,t):
    redactor,scout=EVIDENCE['library']
    weather=EVIDENCE['partners'][1]
    board=EVIDENCE['scoreboard']
    if t<8.2:
        c.header('Two SUBLET purchases and one trial.', 'Library and usage', t)
        rows=[(redactor,'Removed an email from a sample schedule.'),
              (scout,'Tracks how our three public agents respond.'),
              (weather,'14°C at Oakland airport on Dec 18, 2026.')]
        for i,(asset,summary) in enumerate(rows):
            when=.15+i*.95
            if t<when:continue
            y=234+i*171+fade(t,when)
            c.panel(72,y,1456,147)
            c.text(110,y+49,asset['name'],32,INK,BOLD,lim=434)
            c.text(110,y+105,'by '+asset['creator'],24,MUTED,DEMI)
            if 'credits' in asset:
                c.chip(575,y+73,f"{asset['credits']} CREDITS",GREEN,SAGE,21)
            else:
                c.chip(575,y+73,'TRIAL ONLY',BLUE,LIGHT,21)
            c.text(826,y+74,summary,27,INK,DEMI,lim=660)
        caption=['Need-to-Know Redactor removed an email before we shared the room details.',
                 'The SUBLET library lists both Redactor and Kingmaker Scout.',
                 'The weather trial supplied a nearby airport observation for context.'][min(2,int(t/2.72))]
        c.footer(s,t,[caption])
        return
    since=t-8.2
    c.header('What did Kingmaker Scout reveal?', 'Public board snapshot', since)
    c.panel(73,231,1453,492)
    c.text(111,287,'Kingmaker Scout',34,INK,BOLD)
    c.text(445,287,'by '+scout['creator'],24,MUTED,DEMI)
    stamp=datetime.fromisoformat(board['snapshot_utc']).strftime('%d %b %Y   /   %H:%M UTC').upper()
    c.text(1482,287,stamp,24,BLUE,MONO,'r')
    c.line(110,341,1482,341,'#D7E4FF',2)
    c.text(111,388,'ROOMPILOT AGENT',21,MUTED,MONO)
    c.text(570,388,'REPLY TIME',21,MUTED,MONO)
    c.text(1454,388,'SCORE',21,MUTED,MONO,'r')
    for i,item in enumerate(board['agents']):
        when=.3+i*.57
        if since<when: continue
        y=464+i*92+fade(since,when)
        c.text(112,y,item['role'],32,INK,BOLD)
        c.text(570,y,f"{item['seconds']:.2f} s",30,INK,MONO)
        c.box(835,y-13,407,26,LIGHT,13)
        c.box(835,y-13,4.07*item['score']*phase(since,when,.8),26,BLUE,13)
        c.text(1454,y,f"{item['score']} / 100",30,BLUE,MONO,'r')
    caption=['The Kingmaker public board recorded replies from all three RoomPilot agents.',
             'We use these scores and reply times in the health view.',
             'Negotiator took the longest to reply. That guides our next prompt revision.'][min(2,int(since/3.1))]
    c.footer(s,t,[caption])

def public_trials(c,s,t):
    if len(EVIDENCE.get('library',[]))==2 and EVIDENCE.get('scoreboard'):
        return library_view(c,s,t)
    c.header('Two external agents in the confirmation.', 'Trial replies  /  Excerpts', t)
    for i,r in enumerate(EVIDENCE['partners']):
        when=.25+3.8*i
        if t<when:continue
        y=232+i*252+fade(t,when)
        c.panel(74,y,1452,228)
        c.text(112,y+58,r['name'],32,BLUE,BOLD,lim=453)
        c.text(112,y+118,'by '+r['creator'],28,INK,DEMI,lim=452)
        c.text(112,y+176,'18 DEC 2026   /   22:18 UTC',20,MUTED,MONO)
        c.line(595,y+31,595,y+195,'#D7E4FF')
        if t>when+.53:
            c.body(640,y+53+fade(t,when+.53),r['reply'],28,828,4,INK)
    c.footer(s,t,['The first agent removed an email from a sample schedule.',
                  'The second supplied a Dec 18 weather observation from Oakland airport.',
                  'The confirmation advises checking the forecast again before visiting.'])

SCENES=[opening,input_scene,routing,calendar,compare,negotiate,approval,receipt,lost,mismatch,lab,transcript,partners,integrations,opening]

def frame(i,t):
    if reviewed() and i in (11,12,13):
        c=Canvas(i!=13)
        (public_trials if i==13 else public_chat)(c,i,t)
    else:
        c=Canvas(i in (2,5,8,11))
        SCENES[i](c,i,t)
    if i and t<.34:
        cut=round(W*phase(t,0,.34))
        c.box(cut,0,W-cut,H,BLUE,0)
        if t<.27:
            c.box(cut+30,0,W-cut,H,NAVY,0)
    elif i==14 and t>DUR[i]-.45:
        c.im=Image.blend(c.im,Image.new('RGB',(W,H),DARK),phase(t,DUR[i]-.45,.46))
    return c.im

def clip(i):
    target=TEMP/f'scene{i:02d}.mp4'
    part=target.with_suffix('.tmp.mp4')
    cmd=[FF,'-v','error','-y','-f','rawvideo','-pixel_format','rgb24','-video_size',f'{W}x{H}',
         '-framerate',str(FPS),'-i','pipe:0','-an','-vf','scale=in_range=full:out_range=tv:out_color_matrix=bt709,format=yuv420p',
         '-color_primaries','bt709','-color_trc','bt709','-colorspace','bt709',
         '-c:v','libx264','-preset','veryfast','-crf','16','-threads','3',str(part)]
    with subprocess.Popen(cmd,stdin=subprocess.PIPE) as p:
        for n in range(round(DUR[i]*FPS)):
            p.stdin.write(frame(i,n/FPS).tobytes())
        p.stdin.close()
        if p.wait():
            raise RuntimeError('Encoding failed')
    part.replace(target)
    print(f'Encoded scene {i:02d}',flush=True)
    return i

def preview():
    sheet=Image.new('RGB',(1600,5*300),WHITE)
    for i,fn in enumerate(SCENES):
        for j,t in enumerate((2,DUR[i]-1)):
            pic=frame(i,t)
            pic.save(TEMP/f'still{i:02d}-{j}.png')
        sheet.paste(pic.resize((530,298),Image.Resampling.LANCZOS),((i%3)*533,(i//3)*300))
    sheet.save(TEMP/'panels.jpg',quality=93)
    print('Storyboard saved under data/video.')

def finish():
    if not (TEMP/'score.wav').is_file():
        score(TEMP/'score.wav',sum(DUR))
    (TEMP/'clips.txt').write_text(''.join(f"file 'scene{i:02d}.mp4'\n" for i in range(len(DUR))))
    file=ROOT/'output/RoomPilot-demo.mp4'
    file.parent.mkdir(exist_ok=True)
    temp=TEMP/'final.mp4'
    subprocess.run([FF,'-v','error','-y','-f','concat','-safe','1','-i',str(TEMP/'clips.txt'),
                    '-i',str(TEMP/'score.wav'),'-c:v','copy','-c:a','aac','-b:a','160k','-movflags','+faststart',
                    '-metadata','title=RoomPilot | A meeting room within budget',
                    '-metadata','artist=RoomPilot team',str(temp)],check=True)
    temp.replace(file)
    print(file)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--reuse-run',action='store_true')
    p.add_argument('--preview',action='store_true')
    p.add_argument('--scenes',type=int,nargs='+')
    p.add_argument('--no-mux',action='store_true')
    p.add_argument('--workers',type=int,default=2)
    opts=p.parse_args()
    if not opts.reuse_run:
        subprocess.run([str(ROOT/'.venv/bin/python'),'-B',str(ROOT/'scripts/demo_assets/record.py')],check=True)
    setup()
    if opts.preview:
        preview()
    else:
        with concurrent.futures.ProcessPoolExecutor(initializer=setup,max_workers=opts.workers) as pool:
            list(pool.map(clip,opts.scenes if opts.scenes else range(len(DUR))))
        if not opts.no_mux:
            finish()
