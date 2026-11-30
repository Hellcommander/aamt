// Hand-written quad shader for Arendeth Particle FX (kept in AAMT Tools/Qud/ParticleShaders/specs/custom; the spec's
// "quadShader" key makes qud_particle_shader.py copy it instead of generating a particle shader).
// A ball of compressed fire: a churning, swirling surface of flame held tight around a white-hot core, with short
// tongues whipping off the rim. It swells in fast, throbs, then burns away from the outside in.
// Output is premultiplied colour. Coordinates are in "heights" (one height = 25 map tiles), centred on the quad.
Shader "ArendethFX/pc_fx/Fireball"
{
    Properties
    {
        _Count ("Cost, as a particle count (for the renderer's work budget)", Float) = 24.0
        _Scale ("Size multiplier", Float) = 1.0
        _Speed ("Churn speed multiplier", Float) = 1.0
        _Gravity ("Unused", Float) = 0.0
        _Seed ("Seed", Float) = 1.0
        _Tint ("Hot colour override (alpha > 0)", Color) = (0, 0, 0, 0)
        _Tint2 ("Cool colour override (alpha > 0)", Color) = (0, 0, 0, 0)
        _Extent ("Half size of the quad in heights", Float) = 0.25
        _Amt ("Strength", Float) = 1.0
        _T ("Seconds since it started", Float) = 0.0
        _Age ("Seconds since it fired", Float) = 0.0
        _Texel ("Unused", Float) = 0.0
    }
    SubShader
    {
        ZTest Always Cull Off ZWrite Off
        Pass
        {
            CGPROGRAM
            #pragma vertex vert_img
            #pragma fragment frag
            #pragma target 3.0
            #include "UnityCG.cginc"

            float _Count, _Scale, _Speed, _Gravity, _Seed, _Extent, _Amt, _T, _Age, _Texel;
            float4 _Tint, _Tint2;

            float hash(float2 p) { return frac(sin(dot(p, float2(127.1, 311.7))) * 43758.5453); }
            float noise(float2 p)
            {
                float2 i = floor(p), f = frac(p);
                float2 u = f * f * (3.0 - 2.0 * f);
                return lerp(lerp(hash(i), hash(i + float2(1, 0)), u.x), lerp(hash(i + float2(0, 1)), hash(i + float2(1, 1)), u.x), u.y);
            }
            float fbm(float2 p)
            {
                float s = 0.0, a = 0.5;
                for (int o = 0; o < 4; o++) { s += a * noise(p); p = p * 2.03 + 17.3; a *= 0.5; }
                return s / 0.9375;
            }
            float2 rotv(float2 p, float a) { float c = cos(a), s = sin(a); return float2(c * p.x + s * p.y, -s * p.x + c * p.y); }

            float4 frag(v2f_img i) : SV_Target
            {
                float2 P = (float2(i.uv.x, 1.0 - i.uv.y) - 0.5) * 2.0 * _Extent;
                float3 hot = _Tint.a > 0.0 ? _Tint.rgb : float3(1.0, 0.82, 0.30);
                float3 cool = _Tint2.a > 0.0 ? _Tint2.rgb : float3(0.75, 0.14, 0.03);

                float u = _Age;
                float tm = _T * max(_Speed, 0.25) + _Seed * 13.7;
                // swells in fast, then throbs as if squeezed
                float R = 0.034 * _Scale * (0.3 + 0.7 * smoothstep(0.0, 0.1, u)) * (1.0 - 0.07 * sin(u * 21.0) * exp(-u * 2.5));
                float2 q = P / max(R, 1e-4);
                float r = length(q);
                if (r > 1.9) return float4(0, 0, 0, 0);

                // the ball's surface: bulged like a sphere, and swirling faster toward the middle
                float z = sqrt(saturate(1.0 - r * r));
                float2 s = rotv(q / (0.55 + 0.45 * z), tm * 1.1 + (1.0 - min(r, 1.0)) * 2.2);
                float n1 = fbm(s * 2.4 + float2(tm * 0.35, -tm * 0.8));
                float n2 = fbm(s * 5.2 - n1 * 1.8 + float2(-tm * 0.9, tm * 1.6));
                // the rim: flame tongues dragged round the ball
                float2 e = rotv(q, -tm * 0.9 + r * 1.3);
                float lick = fbm(e / max(r, 1e-3) * 1.8 + float2(31.0 + r * 1.5 - tm * 2.0, 31.0 - tm * 1.2));

                float d = r - (0.80 + 0.42 * lick * lick * 1.6);
                float body = smoothstep(0.10, -0.22, d);
                float corona = 0.30 * exp(-max(d, 0.0) * 7.0);
                float core = exp(-r * r * 4.0);
                float heat = body * (0.30 + 0.95 * n2) + corona + 0.32 * core;
                // burning away from the outside in at the end
                float erode = smoothstep(0.55, 1.0, u);
                heat = saturate(heat - erode * (0.35 + 1.1 * (1.0 - n1) + 0.5 * r));

                float3 col = lerp(cool, hot, smoothstep(0.18, 0.62, heat));
                col = lerp(col, lerp(hot, float3(1, 1, 1), 0.6), smoothstep(0.84, 1.0, heat) * (0.55 + 0.45 * z));
                // darker veins between the brighter folds, so it reads as churning fire and not a flat glow
                col *= 0.50 + 0.50 * smoothstep(0.25, 0.60, n2 + 0.35 * core);

                float amt = min(_Amt, 1.5);
                float glow = heat * 1.1 * amt;
                float alpha = saturate(body * 0.8 * min(amt, 1.0) * smoothstep(0.0, 0.25, heat));
                return float4(col * glow, alpha);
            }
            ENDCG
        }
    }
    Fallback Off
}
