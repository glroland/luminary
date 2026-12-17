#!/usr/bin/env python3
"""Renders the burning "Luminary" wordmark shown by the web app and the Android and iOS splashes.

A small fire simulation: heat is fed in along the tops of the wordmark's strokes,
carried upward through turbulence, cooled, and coloured by temperature, with
embers on top. All forcing is periodic, so after two warm-up periods the third
is a seamless loop. Output is deterministic; re-run after changing the wordmark's
font or geometry (web/src/components/Logo.jsx) and commit the results:

    target/venv/bin/python bin/render-logo-flames.py [preview-directory]

Needs numpy, scipy and Pillow.
"""
import os, sys
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.ndimage import map_coordinates, gaussian_filter

ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT=ROOT+"/luminary-slideshow-android/app/src/main/res/font/dancing_script_bold.ttf"
WEB=ROOT+"/web/src/assets"
ANDROID=ROOT+"/luminary-slideshow-android/app/src/main/res/drawable-nodpi"
IOS=ROOT+"/luminary-ios/Luminary/Luminary/Resources"
S=2.5                      # pixels per logo unit
X0,Y0,UW,UH=72,-24,256,108 # frame rectangle in the web logo's units
W,H=int(UW*S),int(UH*S)
FPS,N,SUB=20,60,3
STEPS=N*SUB
rng=np.random.default_rng(11)

def glyph_mask():
    k=4
    font=ImageFont.truetype(FONT,int(round(55*S*k)))
    adv=font.getlength("Luminary")
    big=Image.new("L",(int(adv)+400,int(100*S*k)),0)
    base=int(70*S*k)
    ImageDraw.Draw(big).text((200,base),"Luminary",font=font,fill=255,anchor="ls")
    sx=224*S*k/adv
    big=big.resize((int(round(big.width*sx)),big.height),Image.LANCZOS)
    full=Image.new("L",(W*k,H*k),0)
    full.paste(big,(int(round((88-X0)*S*k-200*sx)),int(round((62.5-Y0)*S*k))-base))
    return np.asarray(full.resize((W,H),Image.LANCZOS),np.float32)/255

def noise(shape,cells,seed):
    """Periodic (in every axis) smooth noise, unit variance; cells = feature size per axis."""
    r=np.random.default_rng(seed)
    f=np.fft.rfftn(r.standard_normal(shape))
    fr=[np.fft.fftfreq(n) for n in shape[:-1]]+[np.fft.rfftfreq(shape[-1])]
    g=np.meshgrid(*fr,indexing="ij")
    k2=sum((gi*c)**2 for gi,c in zip(g,cells))
    f*=np.exp(-k2*4)
    out=np.fft.irfftn(f,s=shape,axes=range(len(shape)))
    return (out/out.std()).astype(np.float32)

mask=glyph_mask()
# Fuel: the upward-facing edges of the strokes burn hardest, the bodies less.
top=np.clip(mask-np.roll(mask,int(2.2*S),axis=0),0,1)
src=gaussian_filter(np.clip(top*1.0+mask*0.35,0,1),0.6*S)
src=np.clip(src*1.25,0,1)

NT=40
def nz(cy,cx,seed): return noise((NT,H,W),(5,cy,cx),seed)
psi_a=nz(16*S,12*S,1); psi_b=nz(7*S,6*S,2); fuel=nz(7*S,7*S,3); cool=nz(9*S,5*S,4)

def sample(f,step,scroll):
    t=step/STEPS*NT; i=int(t)%NT; a=t-int(t)
    dy=int(round(step/STEPS*H*scroll))     # whole periods per loop, so it wraps
    return np.roll(f[i]*(1-a)+f[(i+1)%NT]*a,-dy,axis=0)

yy,xx=np.mgrid[0:H,0:W].astype(np.float32)
heat=np.zeros((H,W),np.float32)
frames=[]
for it in range(STEPS*3):
    s=it%STEPS
    pa=sample(psi_a,s,2); pb=sample(psi_b,s,4)
    psi=pa*5.0*S+pb*1.7*S
    vx=(np.roll(psi,-1,0)-np.roll(psi,1,0))*0.5
    vy=-(np.roll(psi,-1,1)-np.roll(psi,1,1))*0.5
    vx=vx*0.9
    vy=vy*0.7-(0.34+0.42*heat)*S
    heat=map_coordinates(heat,[yy-vy,xx-vx],order=1,mode="constant")
    c=sample(cool,s,3)
    heat=np.clip(heat-(0.017+0.014*np.clip(c,-1,2)),0,1)
    heat*=0.992
    fl=sample(fuel,s,1)
    inj=src*np.clip(0.62+0.34*fl,0,1)
    heat=np.maximum(heat,inj)
    if it>=STEPS*2 and s%SUB==0: frames.append(gaussian_filter(heat,0.45))

# colour: a blackbody-like ramp; alpha rises with temperature
stops=np.array([0,0.07,0.18,0.32,0.5,0.68,0.84,1.0])
rgb=np.array([[150,34,0],[175,38,0],[210,44,0],[236,66,2],[255,118,8],[255,172,32],[255,220,96],[255,246,205]],np.float32)
alp=np.array([0,0.04,0.30,0.62,0.84,0.93,0.97,1.0])

# embers: each lives once per loop (wrapping), rising and drifting
cols=np.where(src.max(0)>0.5)[0]
embers=[]
for _ in range(34):
    x=rng.choice(cols); y=np.argmax(src[:,x]>0.5)
    embers.append((x,y,rng.random(),rng.uniform(.25,.6),rng.uniform(18,46)*S,rng.uniform(-9,9)*S,rng.uniform(.28,.6)*S,rng.random()*6.28))
def ember_layer(fi):
    e=np.zeros((H,W),np.float32)
    for x,y,born,life,rise,drift,r,ph in embers:
        a=((fi/N-born)%1)/life
        if a>=1: continue
        def pos(a): return (x+drift*a+np.sin(ph+a*9)*2.2*S*a, y-rise*a**0.85)
        fade=min(1,a*8)*(1-a)**0.8
        for j in range(6):
            px,py=pos(max(0,a-j*0.012))
            d2=(xx-px)**2+(yy-py)**2
            e=np.maximum(e,fade*(1-j/7)*np.exp(-d2/(r*r)))
    return e

# fade to nothing at the frame's edges so no rectangle ever shows
edge=np.clip(np.minimum(xx,W-1-xx)/(7*S),0,1)*np.clip(yy/(10*S),0,1)*np.clip((H-1-yy)/(4*S),0,1)

out=[]
for fi,h in enumerate(frames):
    col=np.stack([np.interp(h,stops,rgb[:,c]) for c in range(3)],-1)/255
    a=np.interp(h,stops,alp)
    pre=col*a[...,None]
    glow=gaussian_filter(h,5*S)
    ga=np.clip(glow*0.8,0,0.45)
    pre=pre+np.array([1.0,0.36,0.04])*(ga*(1-a))[...,None]; a=a+ga*(1-a)
    e=ember_layer(fi)
    ec=np.stack([np.ones_like(e),0.35+0.55*e,0.05+0.45*e**3],-1)
    pre=pre*(1-e[...,None])+ec*e[...,None]; a=a*(1-e)+e
    a=a*edge; pre=pre*edge[...,None]
    c=np.clip(pre/np.maximum(a,1e-4)[...,None],0,1)
    out.append(Image.fromarray((np.dstack([c,a])*255+0.5).astype(np.uint8),"RGBA"))

# 2 px per unit is plenty at the sizes both apps draw it.
SW,SH=UW*2,UH*2
small=[f.resize((SW,SH),Image.LANCZOS) for f in out]
small[0].save(WEB+"/logo-flames.webp",save_all=True,append_images=small[1:],duration=1000//FPS,loop=0,quality=66,alpha_quality=75,method=5)
small[15].save(WEB+"/logo-flames-still.webp",quality=85,method=6)
COLS=6
sheet=Image.new("RGBA",(SW*COLS,SH*(N//COLS)))
for i,f in enumerate(small): sheet.paste(f,((i%COLS)*SW,(i//COLS)*SH))
for folder in (ANDROID,IOS): sheet.save(folder+"/logo_flames.webp",quality=72,alpha_quality=80,method=5)

def preview(f,bg,top_c,bot_c):
    t=np.clip((yy-(24-Y0)*S)/(45*S),0,1)[...,None]
    grad=np.dstack([np.array(top_c)*(1-t)+np.array(bot_c)*t,mask*255]).astype(np.uint8)
    im=Image.new("RGBA",(W,H),bg)
    im.alpha_composite(f); im.alpha_composite(Image.fromarray(grad,"RGBA"))
    return im

if len(sys.argv)>1:
    pv=Image.new("RGBA",(W*2,H*3))
    for r,i in enumerate((0,20,40)):
        pv.paste(preview(out[i],(10,10,14,255),(255,138,31),(255,243,174)),(0,r*H))
        pv.paste(preview(out[i],(250,250,250,255),(185,43,6),(240,140,0)),(W,r*H))
    pv.save(sys.argv[1]+"/preview.png")
    d=[np.abs(np.asarray(out[i],float)-np.asarray(out[(i+1)%N],float)).mean() for i in range(N)]
    print("mean step difference",np.mean(d[:-1]),"across the loop seam",d[-1])
for p in (WEB+"/logo-flames.webp",WEB+"/logo-flames-still.webp",ANDROID+"/logo_flames.webp",IOS+"/logo_flames.webp"): print(p,os.path.getsize(p))
