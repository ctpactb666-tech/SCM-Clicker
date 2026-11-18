"""Render an exported production scene with the actual GLES2 shaders on surfaceless EGL."""
import ctypes as C,json,math,re,sys,array
from pathlib import Path
from PIL import Image
root=Path(sys.argv[1]);data=json.loads((root/'scene.json').read_text());w,h=data['screen']['w'],data['screen']['h']
E=C.CDLL('libEGL.so.1');E.eglGetProcAddress.argtypes=[C.c_char_p];E.eglGetProcAddress.restype=C.c_void_p
get=C.CFUNCTYPE(C.c_void_p,C.c_uint,C.c_void_p,C.POINTER(C.c_int))(E.eglGetProcAddress(b'eglGetPlatformDisplayEXT'));display=get(0x31DD,None,None)
def ef(name,result,args):
 f=getattr(E,name);f.restype=result;f.argtypes=args;return f
I=C.c_int;P=C.c_void_p;U=C.c_uint;F=C.c_float
assert ef('eglInitialize',U,[P,C.POINTER(I),C.POINTER(I)])(display,C.byref(I()),C.byref(I()))
assert ef('eglBindAPI',U,[U])(0x30A0)
attrs=(I*15)(0x3033,1,0x3040,4,0x3024,8,0x3023,8,0x3022,8,0x3021,8,0x3025,24,0x3038);config=P();num=I()
assert ef('eglChooseConfig',U,[P,C.POINTER(I),C.POINTER(P),I,C.POINTER(I)])(display,attrs,C.byref(config),1,C.byref(num)) and num.value
surface=ef('eglCreatePbufferSurface',P,[P,P,C.POINTER(I)])(display,config,(I*5)(0x3057,w,0x3056,h,0x3038));context=ef('eglCreateContext',P,[P,P,P,C.POINTER(I)])(display,config,None,(I*3)(0x3098,2,0x3038))
assert context and ef('eglMakeCurrent',U,[P,P,P,P])(display,surface,surface,context)
def gl(name,result,args):
 ptr=E.eglGetProcAddress(name.encode());assert ptr,name
 return C.CFUNCTYPE(result,*args)(ptr)
source=(Path(__file__).resolve().parents[1]/'assets/city/perspective-renderer.js').read_text();VS=re.search(r"const VS='([^']+)'",source)[1];FS=re.search(r"const FS='([^']+)'",source)[1]
create=gl('glCreateShader',U,[U]);sour=gl('glShaderSource',None,[U,I,C.POINTER(C.c_char_p),C.POINTER(I)]);compile=gl('glCompileShader',None,[U]);getiv=gl('glGetShaderiv',None,[U,U,C.POINTER(I)])
def shader(kind,text):
 s=create(kind);v=C.c_char_p(text.encode());sour(s,1,C.byref(v),None);compile(s);ok=I();getiv(s,0x8B81,C.byref(ok))
 if not ok.value:
  log=C.create_string_buffer(4096);gl('glGetShaderInfoLog',None,[U,I,C.POINTER(I),P])(s,4096,None,log);raise RuntimeError(log.value)
 return s
program=gl('glCreateProgram',U,[])();attach=gl('glAttachShader',None,[U,U]);attach(program,shader(0x8B31,VS));attach(program,shader(0x8B30,FS));gl('glLinkProgram',None,[U])(program);status=I();gl('glGetProgramiv',None,[U,U,C.POINTER(I)])(program,0x8B82,C.byref(status));assert status.value
print('Compiled production shaders on',gl('glGetString',C.c_char_p,[U])(0x1F01).decode())
gl('glUseProgram',None,[U])(program);gl('glViewport',None,[I,I,I,I])(0,0,w,h);gl('glClearColor',None,[F,F,F,F])(.57,.71,.78,1);gl('glClear',None,[U])(0x4000|0x100);enable=gl('glEnable',None,[U]);enable(0xB71);enable(0xBE2);gl('glDepthFunc',None,[U])(0x203);gl('glBlendFunc',None,[U,U])(0x302,0x303)
loc=gl('glGetUniformLocation',I,[U,C.c_char_p]);gl('glUniform1i',None,[I,I])(loc(program,b'uImage'),0);gl('glUniform1f',None,[I,F])(loc(program,b'uNight'),0);gl('glUniform3fv',None,[I,I,C.POINTER(F)])(loc(program,b'uFog'),1,(F*3)(.57,.71,.78));uc=loc(program,b'uColor')
buf=U();gl('glGenBuffers',None,[I,C.POINTER(U)])(1,C.byref(buf));gl('glBindBuffer',None,[U,U])(0x8892,buf.value);ap=gl('glGetAttribLocation',I,[U,C.c_char_p])(program,b'aClip');au=gl('glGetAttribLocation',I,[U,C.c_char_p])(program,b'aUV');ea=gl('glEnableVertexAttribArray',None,[U]);ac=gl('glGetAttribLocation',I,[U,C.c_char_p])(program,b'aTint');ea(ap);ea(au);ea(ac);vap=gl('glVertexAttribPointer',None,[U,I,U,U,I,P]);vap(ap,4,0x1406,0,40,None);vap(au,2,0x1406,0,40,P(16));vap(ac,4,0x1406,0,40,P(24))
textures={}
def texture(file):
 if file not in textures:
  im=Image.open(root/file).convert('RGBA') if file else Image.new('RGBA',(1,1),(255,255,255,255));t=U();gl('glGenTextures',None,[I,C.POINTER(U)])(1,C.byref(t));gl('glBindTexture',None,[U,U])(0xDE1,t.value)
  parameter=gl('glTexParameteri',None,[U,U,I]);parameter(0xDE1,0x2801,0x2601);parameter(0xDE1,0x2800,0x2601);parameter(0xDE1,0x2802,0x812F);parameter(0xDE1,0x2803,0x812F);raw=C.create_string_buffer(im.tobytes());gl('glTexImage2D',None,[U,I,I,I,I,I,U,U,P])(0xDE1,0,0x1908,im.width,im.height,0,0x1908,0x1401,raw);textures[file]=t.value
 return textures[file]
camera=data['camera'];co,si=math.cos(camera['yaw']),math.sin(camera['yaw']);cp,sp=math.cos(camera['pitch']),math.sin(camera['pitch']);f=h/(2*math.tan(camera['fov']/2));near,far=camera['near'],camera['far']
def point(p):
 x,y,z=p['x']-camera['x'],p['y']-camera['y'],p.get('z',0)-camera['z'];forward=x*co+y*si;right=-x*si+y*co;up=forward*sp+z*cp;depth=forward*cp-z*sp
 return [right*f/(w/2),up*f/(h/2),(far+near)/(far-near)*depth-2*far*near/(far-near),depth,p.get('u',0),p.get('v',0)]
for cmd in data['commands']:
 vertices=[]
 for i in range(1,len(cmd['points'])-1):
  for index in [0,i,i+1]:vertices.extend(point(cmd['points'][index])+(cmd['points'][index].get('tint') or cmd.get('color') or [1,1,1,1]))
 raw=C.create_string_buffer(array.array('f',vertices).tobytes());gl('glBindTexture',None,[U,U])(0xDE1,texture(cmd['image']));gl('glUniform4fv',None,[I,I,C.POINTER(F)])(uc,1,(F*4)(*(cmd.get('color') or [1,1,1,1])));gl('glBufferData',None,[U,C.c_ssize_t,P,U])(0x8892,len(vertices)*4,raw,0x88E0);gl('glDrawArrays',None,[U,I,I])(4,0,len(vertices)//10)
error=gl('glGetError',U,[])();assert error==0,hex(error)
gl('glFinish',None,[])();pixels=C.create_string_buffer(w*h*4);gl('glReadPixels',None,[I,I,I,I,U,U,P])(0,0,w,h,0x1908,0x1401,pixels);im=Image.frombytes('RGBA',(w,h),pixels.raw).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
if(root/'overlay.png').exists():im.alpha_composite(Image.open(root/'overlay.png').convert('RGBA'))
im.save(root/'gpu.png');print('Rendered',len(data['commands']),'surfaces and',len(textures),'textures to',root/'gpu.png')
