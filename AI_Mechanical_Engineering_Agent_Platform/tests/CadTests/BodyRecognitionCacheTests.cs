using System;
using System.Collections.Generic;
using System.IO;
using CadKernel;
using Xunit;

namespace CadTests
{
    public class BodyRecognitionCacheTests : IDisposable
    {
        readonly string root = Path.Combine(Path.GetTempPath(), "cad_rec_cache_" + Guid.NewGuid().ToString("N"));
        string CacheDir { get { return Path.Combine(root, "cache"); } }
        string GeoFile { get { return Path.Combine(root, "P001.x_t"); } }

        public BodyRecognitionCacheTests()
        {
            Directory.CreateDirectory(root);
            File.WriteAllText(GeoFile, "PARASOLID-STUB-CONTENT-V1");
        }

        public void Dispose()
        {
            if (Directory.Exists(root)) Directory.Delete(root, true);
        }

        static PrismDef ValidPrism()
        {
            return new PrismDef
            {
                Axis = "Z",
                From = 0,
                To = 20,
                VolumeMm3 = 8000,
                Box = new[] { 0.0, 0, 0, 20, 20, 20 },
                Loops = new List<Loop2D>
                {
                    new Loop2D
                    {
                        Outer = true,
                        Segs = new List<Seg2>
                        {
                            new Seg2 { T = "L", P = new[] { 0.0, 0, 20, 0 } },
                            new Seg2 { T = "L", P = new[] { 20.0, 0, 20, 20 } },
                            new Seg2 { T = "L", P = new[] { 20.0, 20, 0, 20 } },
                            new Seg2 { T = "L", P = new[] { 0.0, 20, 0, 0 } },
                        }
                    }
                }
            };
        }

        [Fact]
        public void DefaultPipelineHasStableVersionedFingerprint()
        {
            Assert.Equal("prism-v1_sheet-v1", BodyRecognitionPipeline.Default.Fingerprint);
            Assert.Equal(2, BodyRecognitionPipeline.Default.Recognizers.Count);
        }

        [Fact]
        public void SaveAndTryLoadRoundTripValidOutcome()
        {
            string fp = BodyRecognitionPipeline.Default.Fingerprint;
            var saved = new PartRecognitionOutcome
            {
                BodyCount = 2,
                Prisms = new List<PrismDef> { ValidPrism() },
                UnrebuiltReasons = new Dictionary<string, int> { { "复杂自由曲面", 1 } },
            };

            RecognitionCache.Save(CacheDir, GeoFile, fp, saved);
            Assert.True(RecognitionCache.TryLoad(CacheDir, GeoFile, fp, expectedBodies: 2, out var loaded));
            var prism = Assert.Single(loaded.Prisms);
            Assert.Equal("Z", prism.Axis);
            Assert.Equal(20, prism.To);
            Assert.Equal(1, loaded.UnrebuiltReasons["复杂自由曲面"]);
        }

        [Fact]
        public void CacheMissesWhenGeometryOrPipelineFingerprintChanges()
        {
            string fp = BodyRecognitionPipeline.Default.Fingerprint;
            var saved = new PartRecognitionOutcome { BodyCount = 1, Prisms = new List<PrismDef> { ValidPrism() } };
            RecognitionCache.Save(CacheDir, GeoFile, fp, saved);

            // 识别器版本升级后自动失效
            Assert.False(RecognitionCache.TryLoad(CacheDir, GeoFile, "prism-v2_sheet-v1", expectedBodies: 1, out _));

            // 实体数变化自动失效
            Assert.False(RecognitionCache.TryLoad(CacheDir, GeoFile, fp, expectedBodies: 2, out _));

            // 几何内容变动 (SHA-256 变化) 自动失效
            File.WriteAllText(GeoFile, "PARASOLID-STUB-CONTENT-V2");
            Assert.False(RecognitionCache.TryLoad(CacheDir, GeoFile, fp, expectedBodies: 1, out _));
        }

        [Fact]
        public void CorruptedOrInvalidCacheEntryIsSafelyRejected()
        {
            string fp = BodyRecognitionPipeline.Default.Fingerprint;
            string sha = RecognitionCache.ComputeFileSha256(GeoFile);
            Directory.CreateDirectory(CacheDir);
            string entry = RecognitionCache.EntryPath(CacheDir, sha, fp);

            // 损坏 JSON
            File.WriteAllText(entry, "{ not valid json");
            Assert.False(RecognitionCache.TryLoad(CacheDir, GeoFile, fp, expectedBodies: 1, out _));

            // 结构不合法的 PrismDef (轴向无效)
            var bad = new PartRecognitionOutcome
            {
                BodyCount = 1,
                Prisms = new List<PrismDef> { new PrismDef { Axis = "Q", From = 10, To = 5 } },
            };
            RecognitionCache.Save(CacheDir, GeoFile, fp, bad);
            Assert.False(RecognitionCache.TryLoad(CacheDir, GeoFile, fp, expectedBodies: 1, out _));
        }
    }
}
