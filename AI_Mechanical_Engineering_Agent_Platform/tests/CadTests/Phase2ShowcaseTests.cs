using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using CadKernel;
using CadLibrary;
using CadProjects.Phase2Showcase;
using Xunit;

namespace CadTests
{
    public class Phase2ShowcaseTests
    {
        static string PlatformRoot()
        {
            return Env.FindPlatformRoot(AppContext.BaseDirectory);
        }

        [Fact]
        public void DesignInputLoadsAndValidatesWithNoUnknownKeys()
        {
            string dir = Path.Combine(PlatformRoot(), "input", "phase2_showcase");
            var input = DesignInput.Load(dir);
            Assert.Equal("phase2_showcase", input.Project);

            var project = new Phase2ShowcaseProject();
            project.Bind(input);
            Assert.Empty(input.Unknown(project.KnownParams));
            Assert.Empty(project.Validate());

            var files = project.ModelFiles().ToList();
            Assert.Equal(7, files.Count);
            Assert.Equal(Phase2ShowcaseProject.AssemblyName, files[6]);
        }

        [Fact]
        public void AnalyticVolumesMatchClosedFormFormulas()
        {
            var plan = new Phase2Plan();
            Assert.Empty(plan.Validate());

            // P2-001: 100*50*20 + 30*50*15 - pi*25*35 - pi*1*(5 + 1/3)
            Assert.Equal(122500.0 - Math.PI * (875.0 + 16.0 / 3.0), plan.StepBlockVolume, 6);
            // P2-002: 120*60*20 - 20*pi*(16 + 4*4 + 2*9) = 144000 - 1000*pi
            Assert.Equal(144000.0 - 1000.0 * Math.PI, plan.EccentricPlateVolume, 6);
            // P2-003: pi*(64-25)*(70 + 15*pi)
            Assert.Equal(39.0 * Math.PI * (70.0 + 15.0 * Math.PI), plan.SweepElbowVolume, 6);
            // P2-004: 70000 exact frustum
            Assert.Equal(70000.0, plan.LoftVolume, 6);
            // P2-005: 57216 - 1648/3
            Assert.Equal(57216.0 - 1648.0 / 3.0, plan.ShelledHousingVolume, 6);
        }

        [Fact]
        public void AnalyticGearAreaMatchesHighResolutionPolygonIntegral()
        {
            // 用 200 点采样渐开线多边形 (Green 梯形求和) 独立交叉验证解析公式 (1/6)*rb^2*|t1^3-t0^3|
            int prev = Gears.InvolutePoints;
            try
            {
                var segs12 = Gears.External(36, 2.0, out GearInfo gi, backlash: 0.10);
                double analytic = Phase2Plan.AnalyticGearProfileArea(segs12, gi.Rb);

                Gears.InvolutePoints = 200;
                var segs200 = Gears.External(36, 2.0, out GearInfo _, backlash: 0.10);
                double numeric = DensePolygonArea(segs200);

                // 解析面积应在齿根圆与齿顶圆面积之间, 且与高分辨率数值积分误差 < 0.01 mm²
                Assert.InRange(analytic, Math.PI * gi.Rf * gi.Rf, Math.PI * gi.Ra * gi.Ra);
                Assert.InRange(Math.Abs(analytic - numeric), 0, 1e-2);
            }
            finally { Gears.InvolutePoints = prev; }
        }

        static double DensePolygonArea(IReadOnlyList<GearSeg> segs)
        {
            double sum = 0;
            foreach (var seg in segs)
            {
                if (seg.Kind == 'L')
                {
                    sum += 0.5 * (seg.P1[0] * seg.P2[1] - seg.P1[1] * seg.P2[0]);
                }
                else if (seg.Kind == 'A')
                {
                    double dx1 = seg.P1[0] - seg.C[0], dy1 = seg.P1[1] - seg.C[1];
                    double r = Math.Sqrt(dx1 * dx1 + dy1 * dy1);
                    double a1 = Math.Atan2(dy1, dx1), a2 = Math.Atan2(seg.P2[1] - seg.C[1], seg.P2[0] - seg.C[0]);
                    double da = a2 - a1;
                    if (seg.Dir > 0) { while (da <= 0) da += 2 * Math.PI; while (da > 2 * Math.PI) da -= 2 * Math.PI; }
                    else { while (da >= 0) da -= 2 * Math.PI; while (da < -2 * Math.PI) da += 2 * Math.PI; }
                    const int steps = 64;
                    double[] prev = seg.P1;
                    for (int i = 1; i <= steps; i++)
                    {
                        double a = a1 + da * i / steps;
                        double[] cur = i == steps ? seg.P2 : new[] { seg.C[0] + r * Math.Cos(a), seg.C[1] + r * Math.Sin(a) };
                        sum += 0.5 * (prev[0] * cur[1] - prev[1] * cur[0]);
                        prev = cur;
                    }
                }
                else if (seg.Kind == 'S')
                {
                    for (int i = 0; i + 1 < seg.Pts.Count; i++)
                        sum += 0.5 * (seg.Pts[i][0] * seg.Pts[i + 1][1] - seg.Pts[i][1] * seg.Pts[i + 1][0]);
                }
            }
            return sum;
        }

        [Fact]
        public void VerificationExpectationsPassValidation()
        {
            string dir = Path.Combine(PlatformRoot(), "input", "phase2_showcase");
            var project = new Phase2ShowcaseProject();
            project.Bind(DesignInput.Load(dir));
            Assert.Empty(project.Validate());

            var exp = project.MakeExpectations();
            Assert.Empty(Verification.Validate(exp, dir));
            Assert.Equal(6, exp.Parts.Count);
            Assert.Single(exp.Steps);

            // P2-001 1孔 (倒角后 Z=0..34), P2-002 7孔, P2-003 null, P2-004 0孔, P2-005 0孔, P2-006 null
            Assert.Single(exp.Parts[0].Configurations[0].Holes);
            Assert.Equal(0.034, exp.Parts[0].Configurations[0].Holes[0].EndM[2], 9);
            Assert.Equal(7, exp.Parts[1].Configurations[0].Holes.Count);
            Assert.Null(exp.Parts[2].Configurations[0].Holes);
            Assert.Empty(exp.Parts[3].Configurations[0].Holes);
            Assert.Empty(exp.Parts[4].Configurations[0].Holes);
            Assert.Null(exp.Parts[5].Configurations[0].Holes);
        }

        [Fact]
        public void InvalidParametersAreRejected()
        {
            var badSweep = new Phase2Plan { SweepBendR = 8, SweepOd = 16 };
            Assert.NotEmpty(badSweep.Validate());

            var badChamfer = new Phase2Plan { BoxChamfer = 4, ShellT = 4 };
            Assert.NotEmpty(badChamfer.Validate());

            var badMirror = new Phase2Plan { MirrorPlaneX = 10, MirrorSeedX = 12, MirrorHoleD = 6 };
            Assert.NotEmpty(badMirror.Validate());
        }
    }
}
