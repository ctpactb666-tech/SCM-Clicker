"""Bounded ISO BMFF metadata validation; never decode untrusted media on the DB worker."""
import struct

def boxes(data, start, end):
    while start < end:
        if end-start < 8:
            raise ValueError('truncated box')
        size, kind = struct.unpack_from('>I4s', data, start)
        header=8
        if size==1:
            if end-start<16: raise ValueError('truncated extended box')
            size=struct.unpack_from('>Q',data,start+8)[0]
            header=16
        if size<header or size>end-start:
            raise ValueError('invalid box size')
        yield kind,start+header,start+size
        start+=size

def validate_voice(data, claimed):
    top=list(boxes(data,0,len(data)))
    movies=[(a,b) for k,a,b in top if k==b'moov']
    if len(movies)!=1 or not any(k==b'mdat' and b>a for k,a,b in top):
        raise ValueError('missing media')
    if any(k==b'moof' for k,a,b in top):
        raise ValueError('fragmented media')
    movie=list(boxes(data,*movies[0]))
    tracks=[(a,b) for k,a,b in movie if k==b'trak']
    if len(tracks)!=1: raise ValueError('expected one audio track')
    media=[(a,b) for k,a,b in boxes(data,*tracks[0]) if k==b'mdia']
    if len(media)!=1: raise ValueError('missing track media')
    children=list(boxes(data,*media[0]))
    handlers=[(a,b) for k,a,b in children if k==b'hdlr']
    if len(handlers)!=1 or handlers[0][1]-handlers[0][0]<12 or data[handlers[0][0]+8:handlers[0][0]+12]!=b'soun':
        raise ValueError('not audio')
    headers=[(a,b) for k,a,b in children if k==b'mdhd']
    if len(headers)!=1: raise ValueError('missing duration')
    a,b=headers[0]
    if b-a<24: raise ValueError('short media header')
    if data[a]==0:
        scale,ticks=struct.unpack_from('>II',data,a+12)
    elif data[a]==1 and b-a>=36:
        scale,ticks=struct.unpack_from('>IQ',data,a+20)
    else: raise ValueError('invalid media header')
    if not scale: raise ValueError('invalid timescale')
    duration=(ticks*1000+scale-1)//scale
    if not 250<=duration<=180000 or abs(duration-claimed)>2000:
        raise ValueError('invalid duration')
    return duration
