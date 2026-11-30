using System;
using System.Collections.Generic;
using System.Globalization;
using CadKernel;
using Xunit;

namespace CadTests
{
    public class DrawingSpecTests
    {
        [Fact]
        public void DrawingSpecRoundTripsAcrossCultures()
        {
            var originalCulture = CultureInfo.CurrentCulture;
            try
            {
                CultureInfo.CurrentCulture = CultureInfo.GetCultureInfo("de-DE");
                var spec = new DrawingSpec
                {
                    Type = "plate",
                    Fits = new Dictionary<double, string> { { 25.5, "H7" }, { 12.0, "h6" } },
                    Taps = new Dictionary<double, string> { { 8.0, "M8-6H 深16" } },
                    Notes = new List<string> { "去毛刺", "未注倒角 C1" },
                    ParamTable = new List<string[]> { new[] { "模数 m", "2" }, new[] { "齿数 z", "36" } },
                    TurnDiameters = new List<double> { 16.5, 30.0 },
                    ExtraDims = new List<FeatureDimHint>
                    {
                        new FeatureDimHint { View = "main", Orientation = "H", FromMm = 0, ToMm = 30.5, OffsetMm = 16, Prefix = "台阶 ", Fit = "js7" },
                    },
                    Ra = "1.6",
                    DxfNormal = "Z",
                    MainNormal = "Y+",
                };

                string json = spec.ToJson();
                var parsed = DrawingSpec.Parse(json);
                Assert.NotNull(parsed);
                Assert.Equal("plate", parsed.Type);
                Assert.Equal("H7", parsed.Fits[25.5]);
                Assert.Equal("h6", parsed.Fits[12.0]);
                Assert.Equal("M8-6H 深16", parsed.Taps[8.0]);
                Assert.Equal(new[] { "去毛刺", "未注倒角 C1" }, parsed.Notes);
                Assert.Equal(2, parsed.ParamTable.Count);
                Assert.Equal("36", parsed.ParamTable[1][1]);
                Assert.Equal(new[] { 16.5, 30.0 }, parsed.TurnDiameters);
                var hint = Assert.Single(parsed.ExtraDims);
                Assert.Equal(30.5, hint.ToMm, 9);
                Assert.Equal("js7", hint.Fit);
                Assert.Equal("1.6", parsed.Ra);
                Assert.Equal("Z", parsed.DxfNormal);
                Assert.Equal("Y+", parsed.MainNormal);
            }
            finally { CultureInfo.CurrentCulture = originalCulture; }
        }

        [Fact]
        public void NormalizeMainNormalAcceptsSignedOrUnsignedAxesOnly()
        {
            Assert.Equal("Y+", DrawingSpec.NormalizeMainNormal("y"));
            Assert.Equal("Z-", DrawingSpec.NormalizeMainNormal(" z- "));
            Assert.Equal("X+", DrawingSpec.NormalizeMainNormal("X+"));
            Assert.Null(DrawingSpec.NormalizeMainNormal(""));
            Assert.Null(DrawingSpec.NormalizeMainNormal("W+"));
        }

        [Fact]
        public void ResolveMergesLegacyPartFieldsAndRespectsBuyKind()
        {
            var legacyMake = new Part
            {
                Kind = Kind.Make,
                DrwType = "turn",
                Fits = "25:h7;20:k6",
                Taps = "10:M10-6H",
                Notes = "备注1|备注2",
                Table = "模数|2;齿数|36",
                Dias = "16;30",
                Dxf = true,
                DxfNormal = "Z",
                Ra = "1.6",
            };
            var resolved = DrawingSpec.Resolve(legacyMake);
            Assert.Equal("turn", resolved.Type);
            Assert.Equal("h7", resolved.Fits[25]);
            Assert.Equal("k6", resolved.Fits[20]);
            Assert.Equal("M10-6H", resolved.Taps[10]);
            Assert.Equal(new[] { "备注1", "备注2" }, resolved.Notes);
            Assert.Equal("25:h7;20:k6", resolved.FitsLegacy());
            Assert.Equal("16;30", resolved.DiasLegacy());

            var buy = new Part { Kind = Kind.Buy, DrwType = "plate" };
            Assert.Equal("none", DrawingSpec.Resolve(buy).Type);
        }

        [Fact]
        public void MatchHintEdgesSelectsLongestEdgesAtRequestedStepPositions()
        {
            double mm = Sw.MM;
            var segs = new List<Drw.Seg>
            {
                // 左外轮廓 x = -40 mm (两条, 取更长的一条)
                new Drw.Seg { X1 = -40 * mm, Y1 = 0, X2 = -40 * mm, Y2 = 20 * mm },
                new Drw.Seg { X1 = -40 * mm, Y1 = -25 * mm, X2 = -40 * mm, Y2 = 25 * mm },
                // 台阶边 x = -10 mm (距左边缘 30 mm)
                new Drw.Seg { X1 = -10 * mm, Y1 = -15 * mm, X2 = -10 * mm, Y2 = 15 * mm },
                // 右外轮廓 x = +40 mm (距左边缘 80 mm)
                new Drw.Seg { X1 = 40 * mm, Y1 = -25 * mm, X2 = 40 * mm, Y2 = 25 * mm },
                // 水平边: 下 y = -25 mm, 台阶 y = 0 mm, 上 y = 25 mm
                new Drw.Seg { X1 = -40 * mm, Y1 = -25 * mm, X2 = 40 * mm, Y2 = -25 * mm },
                new Drw.Seg { X1 = -10 * mm, Y1 = 0, X2 = 40 * mm, Y2 = 0 },
                new Drw.Seg { X1 = -40 * mm, Y1 = 25 * mm, X2 = 40 * mm, Y2 = 25 * mm },
            };

            var hPair = Drw.MatchHintEdges(segs, new FeatureDimHint { Orientation = "H", FromMm = 0, ToMm = 30 });
            Assert.NotNull(hPair);
            Assert.Equal(50 * mm, Math.Abs(hPair.Item1.Y2 - hPair.Item1.Y1), 9); // 优先选中更长的外轮廓边
            Assert.Equal(-10 * mm, hPair.Item2.X1, 9);

            var vPair = Drw.MatchHintEdges(segs, new FeatureDimHint { Orientation = "V", FromMm = 0, ToMm = 25 });
            Assert.NotNull(vPair);
            Assert.Equal(-25 * mm, vPair.Item1.Y1, 9);
            Assert.Equal(0, vPair.Item2.Y1, 9);

            Assert.Null(Drw.MatchHintEdges(segs, new FeatureDimHint { Orientation = "H", FromMm = 0, ToMm = 55 })); // 无匹配边
            Assert.Null(Drw.MatchHintEdges(segs, new FeatureDimHint { Orientation = "H", FromMm = 30, ToMm = 30 })); // 无效区间
        }
    }
}
