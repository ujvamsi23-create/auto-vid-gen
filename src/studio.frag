#version 330
in vec2 v_uv;
out vec4 fragColor;

uniform vec2 u_resolution;
uniform float u_time;
uniform float u_progress;
uniform int u_scene;       // 0=orbital_cosmos, 1=kinetic_monolith, 2=ocean_horizon, 3=neural_lattice, 4=terrain_grid
uniform int u_motion;      // 0=orbit, 1=dolly_push, 2=flyover
uniform float u_pulse;
uniform vec3 u_accent;
uniform vec3 u_secondary;
uniform sampler2D u_earth;
uniform sampler2D u_overlay;

const float PI = 3.14159265;

mat2 rot2(float a) {
    float c = cos(a), s = sin(a);
    return mat2(c, -s, s, c);
}

float hash12(vec2 p) {
    vec3 p3 = fract(vec3(p.xyx) * 0.1031);
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.x + p3.y) * p3.z);
}

float vnoise(vec2 p) {
    vec2 i = floor(p), f = fract(p);
    vec2 u = f * f * (3.0 - 2.0 * f);
    return mix(mix(hash12(i), hash12(i + vec2(1.0, 0.0)), u.x),
               mix(hash12(i + vec2(0.0, 1.0)), hash12(i + vec2(1.0, 1.0)), u.x), u.y);
}

float fbm(vec2 p) {
    float v = 0.0, a = 0.5;
    mat2 m = rot2(0.55);
    for (int i = 0; i < 4; i++) {
        v += a * vnoise(p);
        p = m * p * 2.04 + vec2(13.1, 7.7);
        a *= 0.5;
    }
    return v;
}

float sdBox(vec3 p, vec3 b) {
    vec3 q = abs(p) - b;
    return length(max(q, 0.0)) + min(max(q.x, max(q.y, q.z)), 0.0);
}

float sdTorus(vec3 p, vec2 t) {
    vec2 q = vec2(length(p.xz) - t.x, p.y);
    return length(q) - t.y;
}

float mapScene(vec3 p, out int matId) {
    matId = 1;
    if (u_scene == 0) {
        // 0: Planetary body + tilted metallic orbital rings + satellite
        float dPlanet = length(p) - 1.15;
        vec3 rp = p;
        rp.xy *= rot2(0.42);
        rp.yz *= rot2(0.28 + 0.08 * sin(u_time * 0.4));
        float dRing = sdTorus(rp, vec2(1.85, 0.045));
        float dRing2 = sdTorus(rp, vec2(2.25, 0.025));
        float ang = u_time * 0.65;
        vec3 satPos = vec3(cos(ang) * 2.05, sin(ang * 0.7) * 0.35, sin(ang) * 2.05);
        float dSat = sdBox(p - satPos, vec3(0.09, 0.06, 0.14)) - 0.02;
        float d = min(dPlanet, min(min(dRing, dRing2), dSat));
        if (d == dPlanet) matId = 2;
        else if (d == dSat) matId = 3;
        return d;
    }
    if (u_scene == 1) {
        // 1: Floating brushed-metal monoliths over specular obsidian plane
        float dFloor = p.y + 1.15;
        vec3 q1 = p - vec3(0.0, 0.18 * sin(u_time * 0.7), 0.0);
        q1.xz *= rot2(u_time * 0.25);
        float mMain = sdBox(q1, vec3(0.55, 1.35, 0.55)) - 0.04;

        vec3 q2 = p - vec3(-1.45, -0.15 + 0.22 * cos(u_time * 0.8), 0.65);
        q2.xz *= rot2(-u_time * 0.35);
        float mLeft = sdBox(q2, vec3(0.32, 0.88, 0.32)) - 0.03;

        vec3 q3 = p - vec3(1.45, 0.05 + 0.2 * sin(u_time * 0.9 + 1.2), 0.55);
        q3.xy *= rot2(0.15);
        q3.xz *= rot2(u_time * 0.3);
        float mRight = sdBox(q3, vec3(0.30, 0.95, 0.30)) - 0.03;

        float d = min(dFloor, min(mMain, min(mLeft, mRight)));
        matId = (d == dFloor) ? 4 : 1;
        return d;
    }
    if (u_scene == 2) {
        // 2: Sculptural ocean waves + monolithic horizon monolith
        float h = 0.26 * fbm(p.xz * 0.9 + vec2(u_time * 0.38, -u_time * 0.22)) - 0.95;
        float dSea = p.y - h;
        vec3 qp = p - vec3(0.0, 0.25, 2.2);
        qp.xz *= rot2(u_time * 0.18);
        float dBeacon = sdBox(qp, vec3(0.45, 1.65, 0.45)) - 0.05;
        float d = min(dSea, dBeacon);
        matId = (d == dSea) ? 4 : 3;
        return d;
    }
    if (u_scene == 3) {
        // 3: Interconnected glass/metallic geometric nodes pulsing cleanly
        float d = 1e5;
        for (int i = 0; i < 6; i++) {
            float fi = float(i);
            float a = fi * (2.0 * PI / 6.0) + u_time * 0.35;
            vec3 pos = vec3(cos(a) * 1.35, 0.42 * sin(a * 2.0 + u_time), sin(a) * 1.35);
            float r = 0.26 + 0.05 * u_pulse * sin(fi + u_time * 3.0);
            float ds = length(p - pos) - r;
            if (ds < d) { d = ds; matId = (i % 2 == 0) ? 3 : 1; }
        }
        float centerS = length(p) - (0.58 + 0.06 * u_pulse);
        if (centerS < d) { d = centerS; matId = 3; }
        return d;
    }
    // 4: Displaced precision topographic wireframe terrain
    float elev = 0.72 * fbm(p.xz * 0.75 + vec2(0.0, u_time * 0.28)) - 1.1;
    matId = 4;
    return p.y - elev;
}

vec3 calcNormal(vec3 p) {
    int dummy;
    vec2 e = vec2(0.0025, 0.0);
    return normalize(vec3(
        mapScene(p + e.xyy, dummy) - mapScene(p - e.xyy, dummy),
        mapScene(p + e.yxy, dummy) - mapScene(p - e.yxy, dummy),
        mapScene(p + e.yyx, dummy) - mapScene(p - e.yyx, dummy)
    ));
}

float calcAO(vec3 p, vec3 n) {
    int dummy;
    float occ = 0.0, sca = 1.0;
    for (int i = 0; i < 4; i++) {
        float h = 0.04 + 0.14 * float(i);
        float d = mapScene(p + h * n, dummy);
        occ += (h - d) * sca;
        sca *= 0.65;
    }
    return clamp(1.0 - 1.8 * occ, 0.0, 1.0);
}

void main() {
    vec2 uv = (gl_FragCoord.xy - 0.5 * u_resolution) / min(u_resolution.x, u_resolution.y);

    // Smooth cinematic camera trajectory driven by LLM camera choreography
    float isPortrait = step(u_resolution.x + 1.0, u_resolution.y);
    float camAngle = (u_motion == 0) ? (u_progress * 0.95 - 0.4) : (0.18 * sin(u_progress * PI));
    float camDist = ((u_motion == 1) ? mix(4.6, 3.35, u_progress) : 4.1) * mix(1.0, 1.50, isPortrait);
    float camY = (u_motion == 2) ? mix(1.85, 0.75, u_progress) : (0.65 + 0.25 * sin(u_progress * PI));

    vec3 ro = vec3(sin(camAngle) * camDist, camY, -cos(camAngle) * camDist);
    vec3 ta = vec3(0.0, (u_scene == 4) ? -0.35 : 0.0, 0.0);
    vec3 ww = normalize(ta - ro);
    vec3 uu = normalize(cross(ww, vec3(0.0, 1.0, 0.0)));
    vec3 vv = cross(uu, ww);
    vec3 rd = normalize(uv.x * uu + uv.y * vv + 1.55 * ww);

    // Studio sky backdrop gradient + subtle distant stars (rich obsidian contrast)
    vec3 sky = mix(vec3(0.010, 0.018, 0.042), u_secondary * 0.085 + vec3(0.018, 0.032, 0.068), clamp(uv.y + 0.5, 0.0, 1.0));
    float starSeed = hash12(floor(gl_FragCoord.xy * 0.35));
    if (starSeed > 0.9965) {
        sky += vec3(0.55) * (0.5 + 0.5 * sin(u_time * 2.0 + starSeed * 60.0));
    }
    vec3 col = sky;

    float t = 0.0;
    int matId = 0;
    bool hit = false;
    for (int i = 0; i < 64; i++) {
        vec3 p = ro + rd * t;
        float d = mapScene(p, matId);
        if (d < 0.0025) {
            hit = true;
            break;
        }
        t += d * 0.85;
        if (t > 18.0) break;
    }

    if (hit) {
        vec3 p = ro + rd * t;
        vec3 n = calcNormal(p);
        vec3 v = -rd;
        float ao = calcAO(p, n);

        vec3 lKey = normalize(vec3(2.8, 3.6, -2.5));
        vec3 lRim = normalize(vec3(-3.0, 1.2, 2.5));
        float diff = max(dot(n, lKey), 0.0);
        float rimDiff = max(dot(n, lRim), 0.0);
        float fresnel = pow(1.0 - max(dot(n, v), 0.0), 3.5);
        vec3 hKey = normalize(lKey + v);
        float spec = pow(max(dot(n, hKey), 0.0), 56.0);

        vec3 baseAlbedo = u_accent * 0.38;
        if (matId == 2) {
            vec2 sphereUv = vec2(atan(n.z, n.x) / (2.0 * PI) + 0.5 + u_time * 0.015, asin(clamp(n.y, -1.0, 1.0)) / PI + 0.5);
            baseAlbedo = texture(u_earth, sphereUv).rgb * 1.15;
        } else if (matId == 3) {
            baseAlbedo = mix(u_accent, u_secondary, 0.45) * 0.75;
        } else if (matId == 4) {
            float grid = smoothstep(0.92, 0.98, max(abs(sin(p.x * 3.14)), abs(sin(p.z * 3.14))));
            baseAlbedo = vec3(0.025, 0.045, 0.08) + u_accent * grid * 0.25;
        }

        vec3 lit = baseAlbedo * (0.14 * ao + 1.35 * diff)
                 + u_secondary * rimDiff * 0.32
                 + mix(vec3(1.0), u_accent, 0.45) * spec * 1.25
                 + u_accent * fresnel * (0.65 + 0.35 * u_pulse);

        float fog = 1.0 - exp(-0.018 * t * t);
        col = mix(lit, sky, clamp(fog, 0.0, 0.92));
    }

    // Filmic ACES-like tone mapping & subtle radial vignette
    vec2 centerUv = gl_FragCoord.xy / u_resolution - 0.5;
    col *= 1.0 - 0.45 * dot(centerUv, centerUv);
    col = pow(col / (col + vec3(0.72)), vec3(0.46));

    // Composite crisp minimal typography layer (Pillow RGBA overlay flipped Y for OpenGL coordinates)
    vec4 ov = texture(u_overlay, vec2(v_uv.x, 1.0 - v_uv.y));
    vec3 finalRgb = mix(col, ov.rgb, ov.a);
    fragColor = vec4(finalRgb, 1.0);
}
