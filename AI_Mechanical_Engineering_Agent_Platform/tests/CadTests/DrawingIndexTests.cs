using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using CadKernel;
using Xunit;

namespace CadTests
{
    [Collection("Run")]
    public class DrawingIndexTests : IDisposable
    {
        readonly string root = Path.Combine(Path.GetTempPath(), "cad_drw_index_" + Guid.NewGuid().ToString("N"));
        string DrwDir { get { return Path.Combine(root, "drawings"); } }

        public DrawingIndexTests()
        {
            Directory.CreateDirectory(DrwDir);
        }

        public void Dispose()
        {
            Run.CloseLog();
            if (Directory.Exists(root)) Directory.Delete(root, true);
        }

        void TouchDrawing(string relFile)
        {
            string full = Path.Combine(DrwDir, relFile.Replace('/', Path.DirectorySeparatorChar));
            Directory.CreateDirectory(Path.GetDirectoryName(full));
            File.WriteAllText(full, "stub");
        }

        [Fact]
        public void WriteIndexToUsesIndexJsonAsSingleSourceAndWritesMarkdownWithoutTsv()
        {
            TouchDrawing("零件图/PG-001.SLDDRW");
            TouchDrawing("装配图/PG-000.SLDDRW");
            var records = new[]
            {
                DrawingRecord.Create("PG-001", "太阳轮", "A3", "2:1", @"零件图\PG-001.SLDDRW", "", 4, 0, null,
                    null, new List<double?[]> { new double?[] { 120.5, 80.25, 36.0 } }),
                DrawingRecord.Create("PG-000", "行星齿轮减速器", "A2", "1:1.5", "装配图/PG-000.SLDDRW", "", 3, null, 4,
                    null, new List<double?[]> { new double?[] { 200.0, 150.0, 180.0 }, new double?[] { 210.0, 90.0, 72.0 } }),
            };

            Drw.WriteIndexTo(DrwDir, records);

            string jsonPath = Path.Combine(DrwDir, "index.json");
            string mdPath = Path.Combine(DrwDir, "图纸目录.md");
            Assert.True(File.Exists(jsonPath));
            Assert.True(File.Exists(mdPath));
            Assert.False(File.Exists(Path.Combine(DrwDir, "index.tsv")));

            var rows = Baseline.ReadIndex(File.ReadAllText(jsonPath));
            Assert.Equal(2, rows.Count);
            var asm = Assert.Single(rows, r => r.File == "装配图/PG-000.SLDDRW");
            Assert.Equal("A2", asm.Size);
            Assert.Equal("1:1.5", asm.Scale);
            Assert.Equal(3, asm.Dims);
            Assert.Equal(4, asm.Balloons);

            var part = Assert.Single(rows, r => r.File == "零件图/PG-001.SLDDRW");
            Assert.Equal("A3", part.Size);
            Assert.Equal("2:1", part.Scale);
            Assert.Equal(4, part.Dims);
            Assert.Equal(0, part.Holes);
            Assert.Null(part.Balloons);

            string md = File.ReadAllText(mdPath);
            Assert.Contains("| 1 | PG-000 | 行星齿轮减速器 | A2 | 1:1.5 | 装配图/PG-000.SLDDRW |", md);
            Assert.Contains("| 2 | PG-001 | 太阳轮 | A3 | 2:1 | 零件图/PG-001.SLDDRW |", md);
        }

        [Fact]
        public void WriteIndexToMergesSurvivingRecordsAndPrunesDeletedFiles()
        {
            TouchDrawing("零件图/P1.SLDDRW");
            TouchDrawing("零件图/P2.SLDDRW");
            Drw.WriteIndexTo(DrwDir, new[]
            {
                DrawingRecord.Create("P1", "件1", "A3", "1:1", "零件图/P1.SLDDRW", "", 2, 1, null, new List<double> { 50.0 }, new List<double?[]>()),
                DrawingRecord.Create("P2", "件2", "A3", "1:2", "零件图/P2.SLDDRW", "", 3, 0, null, new List<double> { 100.0 }, new List<double?[]>()),
            });

            // 删除 P2.SLDDRW, 局部更新 P1 并新增 P3
            File.Delete(Path.Combine(DrwDir, "零件图", "P2.SLDDRW"));
            TouchDrawing("零件图/P3.SLDDRW");
            Drw.WriteIndexTo(DrwDir, new[]
            {
                DrawingRecord.Create("P3", "件3", "A3", "1:5", "零件图/P3.SLDDRW", "", 5, 2, null, null, new List<double?[]>()),
            });

            var rows = Baseline.ReadIndex(File.ReadAllText(Path.Combine(DrwDir, "index.json")));
            Assert.Equal(new[] { "零件图/P1.SLDDRW", "零件图/P3.SLDDRW" }, rows.Select(r => r.File).ToArray());
            Assert.Equal(new[] { 50.0 }, rows[0].Extents);
        }

        [Fact]
        public void WriteIndexToReadsLegacyIndexTsvWhenIndexJsonIsAbsent()
        {
            TouchDrawing("零件图/LEGACY.SLDDRW");
            string tsv = "L-01\t旧件\tA3\t1:2\t零件图/LEGACY.SLDDRW\t\t3\t1\t\t[40,80]\t[[100,50,40],[150,50,80]]\n";
            File.WriteAllText(Path.Combine(DrwDir, "index.tsv"), tsv, new UTF8Encoding(false));

            Drw.WriteIndexTo(DrwDir, Array.Empty<DrawingRecord>());

            var rows = Baseline.ReadIndex(File.ReadAllText(Path.Combine(DrwDir, "index.json")));
            var row = Assert.Single(rows);
            Assert.Equal("零件图/LEGACY.SLDDRW", row.File);
            Assert.Equal("1:2", row.Scale);
            Assert.Equal(3, row.Dims);
            Assert.Equal(1, row.Holes);
            Assert.Equal(new[] { 40.0, 80.0 }, row.Extents);
        }

        [Fact]
        public void ApplyExtentReadingsUpdatesExtentsAndReportsMismatchAndUnread()
        {
            Run.Init(root);
            Run.Begin("idx_test", "idx_test", "idx_test", null);
            Drw.Reset();
            string drwPath = Path.Combine(Run.Drawings, "装配图", "A1.SLDDRW");
            Directory.CreateDirectory(Path.GetDirectoryName(drwPath));
            File.WriteAllText(drwPath, "stub");

            Drw.WriteIndexTo(Run.Drawings, new[]
            {
                DrawingRecord.Create("A1", "总装", "A2", "1:5", "装配图/A1.SLDDRW", "", 3, null, 2, null,
                    new List<double?[]>
                    {
                        new double?[] { 100, 50, 200.0 },
                        new double?[] { 200, 50, 100.0 },
                        new double?[] { 300, 50, 50.0 },
                    }),
            });

            string auditJson = Path.Combine(Run.Checks, "audit.json");
            File.WriteAllText(auditJson, JsonSerializer.Serialize(new
            {
                extents = new[]
                {
                    new
                    {
                        file = "装配图/A1.pdf",
                        marks = new object[]
                        {
                            new { geo = 200.0, read = 200.0, text = "200", dist = 0.5, tol = 0.52 },
                            new { geo = 100.0, read = 95.0, text = "95", dist = 0.4, tol = 0.52 },
                            new { geo = 50.0, read = (double?)null, text = (string)null, dist = (double?)null, tol = (double?)null },
                        }
                    }
                }
            }));

            int total = Drw.ApplyExtentReadings(auditJson, out int unread, out List<string> wrong);
            Assert.Equal(3, total);
            Assert.Equal(1, unread);
            Assert.Single(wrong);
            Assert.Contains("95", wrong[0]);

            var rows = Baseline.ReadIndex(File.ReadAllText(Path.Combine(Run.Drawings, "index.json")));
            Assert.Equal(new[] { 95.0, 200.0 }, rows[0].Extents);
        }
    }
}
