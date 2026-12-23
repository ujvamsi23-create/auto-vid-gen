#version 330
uniform sampler2D earth,photo,card;
uniform vec2 location;
uniform int kind,shot,pin;
uniform float time,progress;
out vec4 color;
const float PI=3.14159265;
float hash(vec2 p){vec3 q=fract(p.xyx*vec3(.1031,.103,.0973));q+=dot(q,q.yzx+33.33);return fract((q.x+q.y)*q.z);}
float noise(vec2 p){
 vec2 id=floor(p),f=fract(p);f=f*f*(3.-2.*f);
 return mix(mix(hash(id),hash(id+vec2(1,0)),f.x),mix(hash(id+vec2(0,1)),hash(id+1.),f.x),f.y);
}
mat2 rot(float a){return mat2(cos(a),sin(a),-sin(a),cos(a));}
vec3 orbit(vec2 p){
 float f=float(shot);
 bool wide=shot%3==0 || pin==1;
 float z=wide?2.95-.46*progress:1.35+.25*progress;
 if(pin==1 && shot%3!=0) z=1.96+.24*progress;
 vec3 eye=vec3(0,0,z);
 vec3 ray=normalize(vec3(p+vec2(.23*cos(f*2.),wide?.04:.58),-2.05));
 float d=dot(ray,eye),h=1.-dot(eye,eye)+d*d;
 vec3 sun=normalize(vec3(.84*cos(f*2.),.55,.36));
 vec3 c=vec3(.005,.012,.035)+.7*pow(hash(floor((p+vec2(progress*.02,0))*480.)),450.);
 c+=vec3(.13,.42,.87)*exp(-abs(h)*16.);
 if(h>0.){
  vec3 n=normalize(eye-ray*(d+sqrt(h))),r=n;
  r.yz=rot(-radians(location.y)+.08*cos(f))*r.yz;
  vec2 uv=vec2(.5+(atan(r.x,r.z)+radians(location.x)+.32*(progress-.5)+.26*sin(f))/6.283185,.5-asin(r.y)/PI);
  vec3 albedo=texture(earth,uv).rgb;
  float sea=smoothstep(.02,.19,albedo.b-albedo.r);
  float nd=dot(n,sun);
  vec3 base=mix(albedo*1.04,vec3(.014,.14,.24)+albedo*.32,sea);
  float mist=noise(uv*100.)*.55+noise(uv*240.+time*.09)*.3+noise(uv*510.)*.15;
  base=mix(base,vec3(.95,.97,1.),smoothstep(.55,.85,mist)*.75);
  float rim=1.-max(0.,dot(n,-ray));
  c=base*(.14+.86*smoothstep(-.15,.75,nd));
  c+=vec3(.13,.56,1.)*pow(rim,2.7)*smoothstep(-.4,.5,nd);
  c+=vec3(1.,.83,.55)*pow(max(0.,dot(reflect(ray,n),sun)),58.)*sea*.85;
  if(pin==1){
    float dist=length((uv-vec2(.5+location.x/360.,.5-location.y/180.))*vec2(6.2,3.14));
    float pulse=fract(time*.59);
    float ring=1.-smoothstep(.001,.005,abs(dist-.062*pulse));
    c=mix(c,vec3(1.,.53,.08),max(1.-smoothstep(.008,.013,dist),ring*(1.-pulse)));
    c+=vec3(.92,.48,.1)*exp(-dist*76.);
  }
 }
 return c;
}
float waves(vec2 q){
 float v=0.,a=.52;
 for(int i=0;i<5;i++){
  v+=a*abs(noise(q+vec2(.4,-.25)*time)-.5);
  q=mat2(1.77,1.2,-1.2,1.77)*q;a*=.54;
 }
 return v;
}
vec3 coast(vec2 p){
 float f=float(shot);
 vec3 r=normalize(vec3(p.x,p.y-.135+.04*progress,-1.65));
 vec3 s=normalize(vec3(.38*cos(f)+.09*progress,.11,-1.));
 float light=max(0.,dot(r,s));
 vec3 haze=vec3(.98,.58,.35);
 vec3 sky=mix(haze,vec3(.07,.27,.46),smoothstep(.0,.33,r.y));
 sky+=vec3(1.,.68,.27)*pow(light,53.)*.54+vec3(1.)*smoothstep(.99966,.99977,light);
 for(int i=0;i<4;i++){
  float j=float(i);
  float x=3.*r.x+f+j*18.+progress*(.08+j*.12);
  float y=(noise(vec2(x,3.))+.33*noise(vec2(4.*x,9.))+.1*noise(vec2(14.*x,1.))-.55)*.22-.02*j;
  if(r.y<y) sky=mix(vec3(.026,.081,.12),haze,.46-.11*j);
 }
 if(r.y>=0.)return sky;
 float t=-1./r.y;
 vec2 q=r.xz*t+vec2(time*.23,time*.58);
 float a=waves(q);
 vec3 n=normalize(vec3(a-waves(q+vec2(.034,0)),.11,a-waves(q+vec2(0,.034))));
 vec3 refl=reflect(r,n);
 vec3 sea=mix(vec3(.006,.10,.16),vec3(.24,.39,.47),clamp(.46+refl.y*.55-a,0.,1.));
 sea+=vec3(1.,.61,.26)*pow(max(0.,dot(refl,s)),115.)*1.52;
 return mix(sea,sky,smoothstep(18.,290.,t));
}
// A mechanical timepiece with independent brass wheels and a moving second hand.
vec3 clockwork(vec2 p){
 float f=float(shot);
 vec3 eye=vec3(.42*cos(f+progress),-.26+.37*progress,1.65-.3*progress);
 vec3 front=normalize(-eye),right=normalize(cross(front,vec3(0,1,0)));
 vec3 r=normalize(1.7*front+right*p.x+cross(right,front)*p.y);
 vec3 c=vec3(.018,.028,.04);
 for(int i=0;i<6;i++){
  float j=float(i),depth=.024*j;
  vec2 q=eye.xy+r.xy*((depth-eye.z)/r.z);
  vec2 pos=i==0?vec2(-.42,.05):i==1?vec2(.34,-.22):i==2?vec2(-.08,-.3):i==3?vec2(.19,.19):i==4?vec2(-.27,.16):vec2(.54,.08);
  float rad=i==0?.38:i==1?.31:i==2?.205:i==3?.32:i==4?.16:.15;
  vec2 v=(q-pos)/rad;
  float a=atan(v.y,v.x),d=length(v);
  float angle=a+((i%2==0)?1.:-1.)*(time+f)*.056/rad;
  float tooth=1.+.048*smoothstep(-.45,.1,cos(angle*round(90.*rad)));
  float side=length(v+vec2(.012,.063));
  if(side<tooth && side>.77)c*=.28;
  if(d<tooth&&(d>.8||d<.24||abs(sin(angle*4.))*d<.06)){
    float edge=min(abs(d-.81),min(abs(d-tooth),abs(d-.235)));
    float streak=pow(max(0.,cos(a*2.+progress*1.4)),6.);
    vec3 metal=i%3==0?vec3(.35,.56,.61):vec3(.85,.46,.15);
    c=metal*(.36+.28*cos(a+2.)+.65*streak+.09*noise(q*930.));
    c+=vec3(1.,.82,.56)*(.85*exp(-edge*150.)+.21*streak);
    if(d<.105)c=vec3(.1,.15,.2)+.55*exp(-length(v+vec2(.036,-.04))*26.);
  }
 }
 vec2 uv=eye.xy+r.xy*((.19-eye.z)/r.z);
 float a=atan(uv.y,uv.x),d=length(uv);
 if(abs(d-.41)<.004||abs(d-.44)<.002|| (d<.41&&d>.38&&cos(60.*a)>.96))c=vec3(1.,.85,.54);
 vec2 hand=rot(-time*.10472-f)*uv;
 if((abs(hand.x)<.003&&hand.y<.39&&hand.y>-.07)||d<.018)c=vec3(.98,.31,.12);
 return c;
}
void main(){

 vec2 screen=gl_FragCoord.xy/vec2(1920,1080);
 vec2 p=(screen-.5)*vec2(1.777778,-1.);
 vec3 c;
 if(kind==1){
  vec2 dim=vec2(textureSize(photo,0));
  float ratio=dim.x/dim.y;
  vec2 q=(screen-.5)*min(vec2(1),vec2(1.77778/ratio,ratio/1.77778));
  float u=shot%2==0?progress:1.-progress;
  c=texture(photo,q*(.91-.09*u)+.5+vec2(.046*u,-.024*u)).rgb;
 }else if(kind==2)c=coast(p);
 else if(kind==3)c=clockwork(p);
 else c=orbit(p);
 c*=1.-.28*dot(p,p);
 c+=.012*(hash(gl_FragCoord.xy+floor(time*30.))-.5);
 vec4 text=texture(card,screen);
 c=mix(c,text.rgb,text.a*smoothstep(.0,.34,time)*(1.-smoothstep(2.,2.65,time)));
 color=vec4(c*(.67+.33*smoothstep(.0,.08,min(progress,1.-progress))),1.);
}
