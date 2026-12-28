#pragma once

// 使用 light_transitions.cpp 的字面坐标和预乘颜色。p 从清晰字面走向透明，回拖时只依赖当前帧。
namespace subtitle::skia::atmosphere {

// 不同距离的树冠随风错开。散景圆心锁定在附近的真实墨迹，空行不会凭空产生光斑。
inline constexpr char leaves[] = R"(
    float canopy(float2 q) {
        float2 g = floor(q), f = smoothstep(float2(0.0), float2(1.0), fract(q));
        float a = mix(hash(g), hash(g + float2(1.0,0.0)), f.x);
        float b = mix(hash(g + float2(0.0,1.0)), hash(g + 1.0), f.x);
        return mix(a, b, f.y);
    }
    half4 main(float2 pos) {
        float2 q = (pos - center) / em;
        float2 w = q + float2(0.20 * sin(q.y * 2.1 + p * 6.0) - 0.37 * p, 0.11 * cos(q.x * 3.1 + p * 4.6));
        float leaf = 0.57 * canopy(w * 2.57 + 9.0) + 0.28 * canopy(w * 5.1 - p) + 0.15 * canopy(q * 10.7);
        float sun = smoothstep(0.32, 0.63, leaf);
        float live = smoothstep(0.0,0.21,p) * (1.0 - smoothstep(0.62,1.0,p));
        float t = p + 0.43 * (leaf - 0.51);
        half4 src = content.eval(pos);
        float3 warmth = mix(float3(0.31,0.69,0.43), float3(1.0,0.94,0.52), sun);
        src.rgb = mix(src.rgb, half3(warmth) * src.a, half(live * 0.89));
        src *= half(1.0 - smoothstep(0.22, 0.86, t));
        float circles = 0.0;
        float2 grid = q / 0.455;
        for (int i = 0; i < 9; ++i) {
            float2 id = floor(grid) + float2(mod(float(i),3.0),floor(float(i)/3.0)) - 1.0;
            float n = hash(id + 14.0);
            float2 pivot = id + 0.14 + 0.72 * float2(n,hash(id + 41.0));
            float2 d = pivot - grid + float2(0.36*sin(n*38.0 + p*5.5),0.08 - 0.32*p);
            float r = length(d) / (0.068 + 0.405*n*n);
            if (r < 1.38) {
                float2 sampleAt = center + em * 0.455 * pivot;
                float alpha = max(float(content.eval(sampleAt).a),
                                  float(content.eval(sampleAt+float2(.085,.12)*em).a) * .82);
                float shimmer = 0.72 + 0.28 * sin(n*23.0 + 8.0*p);
                circles += alpha * shimmer * (1.0 - smoothstep(0.69,1.38,r))
                         * (0.81 - 0.52 * n + 0.25 * bell((r-0.87)*8.0));
            }
        }
        float ray = sin(7.2*(q.x+q.y*.43)-p*3.0);
        float nearInk = 0.0;
        for (int i=1;i<=5;++i) {
            nearInk += .2*float(content.eval(pos+float2(-.045,.11)*float(i)*em).a);
        }
        float lightShaft = (.46+.41*ray) * sun * nearInk * live;
        return over(light(float3(1.0,0.98,0.69), circles*1.37*live),over(src,light(warmth,lightShaft)));
    }
)";

// 掠过的车窗带有窗框、竖向分隔和横向拖影，前后两排亮度不同。
inline constexpr char train[] = R"(
    half4 main(float2 pos) {
        float2 q = local(pos - center);
        float2 h = extent();
        float x = q.x + 0.16*q.y;
        float head = mix(-h.x-1.5,h.x+2.8,p);
        float dx = head-x;
        float live = smoothstep(0.0,0.1,p) * (1.0-smoothstep(.86,1.0,p));
        float phase = (x - p*(h.x*2.0+6.4))/1.17;
        float id = floor(phase);
        float f = fract(phase);
        float pane = smoothstep(.065,.155,f) * (1.0-smoothstep(.81,.90,f));
        float post = bell((f-.62)*58.0);
        float y = abs(q.y+0.025);
        float glass = (1.0-smoothstep(.32,.46,y)) * pane * (1.0-.82*post);
        float roof = bell((q.y+0.47)*68.0) + .49 * bell((q.y-.45)*92.0);
        float3 tint = mix(float3(.44,.83,1.0),float3(1.0,.74,.33),smoothstep(.12,.36,hash(float2(id,3.0))));
        float gate = bell((dx-.72)*.60) * live;
        float cover = smoothstep(-.83,.30,dx);
        half4 src = content.eval(pos);
        half4 smear = half4(0.0);
        for(int i=0;i<15;++i) {
            float s = float(i)/15.0;
            smear += content.eval(pos-axis*em*(.05+s*1.12)) * half((1.0-s)*.083);
        }
        float a = float(src.a);
        src.rgb = mix(src.rgb,half3(tint)*src.a,half(gate*(.58+.40*glass)));
        src *= half((1.0-smoothstep(-.38,1.37,dx))*(1.0-gate*(1.0-glass)*.68));
        float v = float(smear.a);
        float lane = 1.0-smoothstep(h.x,h.x+.84,abs(q.x));
        float body = glass*(.32+.21*hash(float2(5.0,id))) + .76*roof + .52*bell((f-.13)*32.0)*glass;
        float streak = v*(.21+glass*.67)*cover + .42*glass*a;
        return over(src, over(light(float3(1.0,.96,.79),gate*streak),
                              light(tint,gate*(lane*body+v*.49))));
    }
)";

// 斜向的月光扫过字面的明暗交界。用同心采样形成软焦轮廓，明暗两侧保留原来的描边。
inline constexpr char moon[] = R"(
    half4 main(float2 pos) {
        float2 q = local(pos - center);
        float2 h = extent();
        float x = q.x + .58*q.y;
        float span = h.x+.58*h.y+1.46;
        float d = x - (2.0*p-1.0)*span;
        float gate = smoothstep(.0,.19,p)*(1.0-smoothstep(.80,1.0,p));
        float lit = bell(d*.94)*gate;
        float fade = smoothstep(-.48,1.14,-d);
        float radius = em * (.009+.16*fade);
        float blur = 0.0;
        for (int i=0;i<10;++i) {
            float a = float(i)*2.39996;
            blur += .10*float(content.eval(pos+float2(cos(a),sin(a))*radius*sqrt(float(i+1)*.17)).a);
        }
        half4 src=content.eval(pos);
        src.rgb=mix(src.rgb,half3(.90,.97,1.0)*src.a,half(lit));
        src*=half(1.0-fade);
        float beams = .23*bell(d*2.8)+.19*bell((d-.153)*14.0)+.10*bell((d+.48)*24.0);
        float taper = 1.0-smoothstep(.11,1.22,abs(q.y)-h.y);
        float rays = gate * beams * taper * (1.0-smoothstep(.0,.91,abs(q.x)-h.x));
        float2 diamond = float2(d,q.y-.20*sin(7.0*p));
        float star = bell(diamond.x*37.0)*bell(diamond.y*4.7) + bell(diamond.y*59.0)*bell(d*3.6);
        float glow = lit*(blur*.95 + .18*bell(length(diamond)*3.4)) + rays;
        return over(light(float3(.94,.99,1.0),star*gate*edgeFade(q,h)),over(src,light(float3(.52,.76,1.0),glow)));
    }
)";

// 多层反向回溯墨流。低频涡旋带动整体上升，高频褶皱把原始笔画拉成半透明的细丝。
inline constexpr char ink[] = R"(
    float2 curl(float2 x) {
        return float2(sin(x.y+sin(x.x*1.33)),cos(x.x-.8*sin(x.y)));
    }
    half4 main(float2 pos) {
        float2 q=(pos-center)/em;
        float strength=smoothstep(.0,.95,p);
        float2 v = q + float2(.07*p,.58*strength);
        float2 swirl = curl(v*3.4+float2(.71*p,1.04*p));
        float2 fold = curl(v*7.6+2.66*swirl);
        float2 silk = curl(v*17.5+3.1*fold+2.27*swirl);
        float2 flow = (.34*swirl+.12*fold+.045*silk)*strength;
        float2 advect = float2(.16*sin(v.y*3.6+swirl.x),.98+.22*fold.y)*strength;
        float2 s = pos + em*(flow+advect*.62);
        half4 body=content.eval(s);
        float cloud=0.0;
        for(int i=0;i<7;++i) {
            float u = float(i)/6.0-.5;
            float2 plume = advect*u + flow*(.56*sin(3.8*u));
            cloud += float(content.eval(s+em*plume).a) * (1.0-abs(u)*1.4)*.176;
        }
        float w = smoothstep(.05,.53,p);
        float rim = smoothstep(.30,.91,silk.y);
        float3 pigment = mix(float3(.078,.18,.33),float3(.37,.84,.88),.50+.48*fold.x);
        float endFade=1.0-smoothstep(.44,1.0,p);
        body.rgb=mix(body.rgb,half3(pigment)*body.a,half(w*(.67+.29*rim)));
        float a = (1.0-.82*smoothstep(.31,.94,p)) * endFade;
        body*=half(a);
        float3 smoke = mix(float3(.20,.43,.70),float3(.81,.93,1.0),.28+.55*rim);
        return over(body,light(smoke,cloud*w*endFade*(1.16+.36*silk.x)));
    }
)";

// 磁头偏移在局部水平带内发生。红蓝通道分离，消磁时拖出经低通采样的亮度尾迹。
inline constexpr char tape[] = R"(
    half4 main(float2 pos) {
        float2 q=(pos-center)/em;
        float level=smoothstep(.01,.62,p);
        float band=q.y-(p-.5)*(size.y/em+1.15);
        float bend = .49*bell(11.0*band) - .31*bell(21.0*(band+.088));
        bend += .18*bell((band-.21)*23.0) + .22*bell((band+.47)*43.0);
        float row = floor(pos.y*.69);
        float n = hash(float2(row,3.0))-.5;
        float phase = p*18.0;
        float flutter = sin(phase+17.0*q.y+1.6*sin(phase*.41+q.y*4.6));
        float dx = level*(.043*flutter + .044*n) + bend*smoothstep(.02,.27,p);
        float2 at = pos-float2(em*dx,em*.007*level*sin(phase*.61));
        float2 slip = float2(em*(.084*level+.08*abs(bend)),0.0);
        half4 base=content.eval(at);
        half4 red=content.eval(at+slip);
        half4 blue=content.eval(at-slip);
        half4 smear=half4(0.0);
        for (int i=1;i<=6;++i) smear+=content.eval(at-slip*float(i)*1.25)*half(.125);
        half coverage=max(base.a,max(red.a,blue.a));
        half3 color=half3(red.r,base.g,blue.b);
        color+=half3(red.a*.16,base.a*.12,blue.a*.22)*half(level);
        half4 distorted=half4(min(color,half3(coverage)),coverage);
        half4 ghost=half4(.30,.89,.92,1.0)*smear.a*half(.55*level);
        float loss=1.0-smoothstep(.42,1.0,p+.20*n);
        float tracking = 1.0-level*(.24+.19*sin(2.35*pos.y)+.51*bell(75.0*(band+.04)));
        half4 outputColor=over(mix(distorted,smear,half(.46*level*level)),ghost);
        return outputColor*half(max(.0,loss*tracking));
    }
)";
} // namespace subtitle::skia::atmosphere
