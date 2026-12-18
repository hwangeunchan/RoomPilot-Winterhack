"""Original instrumental score. Synthesize all sounds directly, with no samples."""
import math
import wave
import numpy as np


def score(path, duration):
    hz = 44100
    beat = 60 / 96
    size = int(duration * hz)
    mix = np.zeros((size, 2), dtype='float32')
    rng = np.random.default_rng(1729)
    tau = np.pi * 2

    def add(start, data, pan=0):
        i = int(start*hz)
        if i >= size:
            return
        n = min(len(data), size-i)
        mix[i:i+n,0] += data[:n] * math.sqrt(1-pan)
        mix[i:i+n,1] += data[:n] * math.sqrt(1+pan)

    def key(start, note, length, volume, tone, pan=0):
        t = np.arange(int(hz*length)) / hz
        freq = 440 * 2 ** ((note-69)/12)
        phase = tau*freq*t
        if tone=='soft':
            y = (.65*np.sin(phase) + .21*np.sin(phase*1.003) + .14*np.sin(phase*2.002))
            env = (1-np.exp(-21*t))*np.exp(-1.7*t/length)
        elif tone=='low':
            y = np.sin(phase) + .26*np.sin(phase*2)*np.exp(-6*t) + .1*np.sin(phase*3)
            env = (1-np.exp(-110*t))*np.exp(-2.4*t/length)
        else:
            y = np.sin(phase + .75*np.sin(phase*2.003)*np.exp(-10*t)) + .1*np.sin(phase*3)
            env = (1-np.exp(-350*t))*np.exp(-5.2*t/length)
        y *= volume * env * np.minimum(1,(length-t)/.12)
        add(start,y,pan)
        if tone=='bell':
            add(start+beat*.75, y*.23, -.5)
            add(start+beat*1.5, y*.1, .4)

    def hit(start, kind, gain):
        t = np.arange(int(hz*.32))/hz
        noise = rng.standard_normal(len(t))
        if kind=='kick':
            data = np.sin(tau*(51*t+2.2*(1-np.exp(-39*t))))*np.exp(-19*t)
        elif kind=='tap':
            data = (.34*noise + .6*np.sin(1250*t)*np.exp(-24*t))*np.exp(-37*t)
        else:
            data = np.diff(noise,prepend=0) * np.exp(-92*t)
        add(start,data*gain*np.minimum(1,t/.003),.38 if kind=='hat' else 0)

    chords = [(41,[57,60,64,67]),(43,[55,59,62,69]),(40,[55,59,62,67]),(45,[55,60,64,71]),
              (38,[53,57,60,64]),(43,[53,57,59,62]),(36,[52,55,59,62]),(36,[52,57,60,67])]
    patterns = [
        [(0,1),(.75,2),(1.5,3),(3,2)],
        [(.5,1),(2,2),(2.75,0)],
        [(0,2),(1,1),(1.5,3),(3.5,0)],
        [(.75,2),(2.5,1)],
        [(0,0),(1.5,3),(2.25,2),(3,1)],
        [(.5,1),(1,0),(2,3)],
        [(0,3),(1.5,2),(2,1)],
        [(1,0),(2.5,1),(3.25,2)],
    ]
    bars=round(duration/beat/4)
    for bar in range(bars):
        at = bar*beat*4
        root,notes = chords[bar%8]
        if bar>=bars-2:
            root,notes=chords[6]
        sparse=bar<3 or 40<=bar<45 or bar>=bars-3
        for i,note in enumerate(notes):
            key(at+i*.034,note,3.1,.056,'soft',i*.34-.5)
            if not sparse and (bar//4)%3!=2:
                key(at+beat*(2+.5*(bar%2))+i*.012,note,1.3,.03,'soft',.45-i*.25)
        key(at,root,2.15,.16,'low')
        if not sparse:
            key(at+beat*2.5,root+7,beat*.76,.09,'low')
            for tick in (0,2.5):
                hit(at+tick*beat,'kick',.19)
            for tick in (1,3):
                hit(at+tick*beat,'tap',.088)
            for tick in (.5,1.5,2.5,3.5):
                hit(at+tick*beat,'hat',.028 if tick<3 else .019)
        if bar<bars-1:
            for j,(tick,note) in enumerate(patterns[bar%8]):
                if sparse and j%2: continue
                if bar in (13,22,31,50,59): continue
                key(at+tick*beat,notes[note]+(0 if bar//8%3==1 and j==0 else 12),1.58,.065 if j==0 else .053,'bell',.17*(-1)**j)
        else:
            key(at,72,2.5,.1,'bell')
    for delay, level in ((.071,.084),(.113,.055),(.164,.048),(.247,.03)):
        n=int(hz*delay)
        mix[n:]+=mix[:-n,::-1]*level
    mix[:hz] *= np.linspace(0,1,hz)[:,None]
    mix[-2*hz:]*=np.linspace(1,0,2*hz)[:,None]
    mix = np.tanh(1.62*mix)
    with wave.open(str(path),'wb') as out:
        out.setparams((2,2,hz,size,'NONE',''))
        out.writeframes((mix*30000).astype('<i2').tobytes())
