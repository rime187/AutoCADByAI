using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;
using CadKernel;
using CadProjects.PlanetaryGear;
using Xunit;

namespace CadTests
{
    /// <summary>
    /// Phase 3 会话隔离、RunContext 并发、增量零件查表与外挂项目加载纯逻辑单测 (不启动 SolidWorks)。
    /// 刻意不加入 [Collection("Run")], 直接验证多异步作用域并存无串扰。
    /// </summary>
    public class RunContextTests
    {
        [Fact]
        public async Task ConcurrentRunContextsAreFullyIsolated()
        {
            string outerRoot = Path.Combine(Path.GetTempPath(), "cad_ctx_outer_" + Guid.NewGuid().ToString("N"));
            using (RunContext.BeginScope(new RunContext { PlatformRoot = outerRoot }))
            {
                Drw.PartGeneralNote = "OuterNote";

                var tasks = Enumerable.Range(0, 6).Select(i => Task.Run(async () =>
                {
                    string fakeRoot = Path.Combine(Path.GetTempPath(), "cad_ctx_test_" + i + "_" + Guid.NewGuid().ToString("N"));
                    using (RunContext.BeginScope(new RunContext { PlatformRoot = fakeRoot }))
                    {
                        Run.Init(fakeRoot);
                        Cat.Reset();
                        Std.Reset();
                        Drw.Reset();

                        Cat.ProjectName = "Proj_" + i;
                        Cat.Reg["PART_" + i] = Path.Combine(fakeRoot, "p" + i + ".SLDPRT");
                        Drw.PartGeneralNote = "Note_" + i;
                        Drw.ForceA0.Add("asm_" + i);
                        RunContext.Current.FastenerSets["FS_" + i] = "bolt_" + i;

                        await Task.Delay(15 + (i % 3) * 10);

                        Assert.Equal(fakeRoot, Run.PlatformRoot);
                        Assert.Equal("Proj_" + i, Cat.ProjectName);
                        Assert.Single(Cat.Reg);
                        Assert.True(Cat.Reg.ContainsKey("PART_" + i));
                        Assert.Equal("Note_" + i, Drw.PartGeneralNote);
                        Assert.Single(Drw.ForceA0);
                        Assert.Contains("asm_" + i, Drw.ForceA0);
                        Assert.Single(RunContext.Current.FastenerSets);
                    }
                })).ToArray();

                await Task.WhenAll(tasks);
                Assert.Equal(outerRoot, Run.PlatformRoot);
                Assert.Equal("OuterNote", Drw.PartGeneralNote);
            }
        }

        [Fact]
        public async Task CadSessionScopesAreIsolatedPerAsyncFlow()
        {
            var outer = new CadSession { PartTpl = "outer.prtdot" };
            using (CadSession.Use(outer))
            {
                var tasks = Enumerable.Range(0, 4).Select(i => Task.Run(async () =>
                {
                    var sess = new CadSession { PartTpl = "tpl_" + i + ".prtdot", AsmTpl = "asm_" + i + ".asmdot" };
                    using (CadSession.Use(sess))
                    {
                        await Task.Delay(10);
                        Assert.Equal("tpl_" + i + ".prtdot", Sw.PartTpl);
                        Assert.Equal("asm_" + i + ".asmdot", Sw.AsmTpl);
                        Assert.Same(sess, CadSession.Current);
                    }
                })).ToArray();

                await Task.WhenAll(tasks);
                Assert.Equal("outer.prtdot", Sw.PartTpl);
                Assert.Same(outer, CadSession.Current);
            }
        }

        [Fact]
        public void RunContextUseDoesNotCloseOwnerLog()
        {
            string tmp = Path.Combine(Path.GetTempPath(), "cad_use_log_" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(tmp);
            try
            {
                using (RunContext.BeginScope(new RunContext { PlatformRoot = tmp }))
                {
                    string dir = Run.Begin("unit_task", "unit_proj", "Unit", null);
                    var owner = RunContext.Current;
                    Assert.NotNull(owner.LogFile);

                    using (RunContext.Use(owner))
                    {
                        Assert.Equal(dir, Run.Dir);
                    }
                    // Use 退出不得关闭持有者的 run.log
                    Assert.NotNull(owner.LogFile);
                    Run.Check("测试", true, "日志保持打开");
                }
                // BeginScope 退出后自动释放日志句柄, 目录可删除
            }
            finally
            {
                if (Directory.Exists(tmp)) Directory.Delete(tmp, true);
            }
        }

        [Fact]
        public void LazyCatalogLookupAndReuseExistingPartsWorkWithoutSolidWorks()
        {
            string tmp = Path.Combine(Path.GetTempPath(), "cad_lazy_test_" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(tmp);
            try
            {
                using (RunContext.BeginScope(new RunContext { PlatformRoot = tmp, Dir = tmp }))
                {
                    Directory.CreateDirectory(Run.Models);
                    Cat.Reset();
                    Cat.Lazy = true;

                    string p1 = Cat.Make(new Part { Id = "P2_1", Code = "P2-001", Name = "台阶块" }, _ => { });
                    string p2 = Cat.Make(new Part { Id = "P2_2", Code = "P2-002", Name = "镜像板" }, _ => { });

                    Assert.True(Cat.TryFindPartId("p2_1", out string id1, out Part def1));
                    Assert.Equal("P2_1", id1);
                    Assert.Equal("P2-001", def1.Code);

                    Assert.True(Cat.TryFindPartId("P2-002", out string id2, out Part def2));
                    Assert.Equal("P2_2", id2);
                    Assert.Equal("镜像板", def2.Name);

                    Assert.False(Cat.TryFindPartId("NO_SUCH_PART", out _, out _));

                    // 模拟 P2_1 已存在于磁盘并登记在 registry.tsv, P2_2 缺失
                    File.WriteAllText(p1, "dummy");
                    Cat.Reg["P2_1"] = p1;
                    Cat.Reg["P2_2"] = p2; // 磁盘上不存在
                    Cat.ReuseExistingBuiltParts();

                    Assert.False(RunContext.Current.Pending.ContainsKey(p1));
                    Assert.True(RunContext.Current.Pending.ContainsKey(p2));
                }
            }
            finally
            {
                if (Directory.Exists(tmp)) Directory.Delete(tmp, true);
            }
        }

        [Fact]
        public void ProjectLoaderDiscoversBuiltInAndExternalAssembly()
        {
            var builtinAsm = typeof(PlanetaryGearbox).Assembly;
            var all = ProjectLoader.Discover(builtinAsm);
            Assert.Contains(all, p => p.Id == "planetary_gear");
            Assert.Contains(all, p => p.Id == "phase2_showcase");

            // 以内置 DLL 路径模拟外挂程序集加载
            var ext = ProjectLoader.Find(builtinAsm, "phase2_showcase", builtinAsm.Location);
            Assert.Equal("phase2_showcase", ext.Id);

            Assert.Throws<FileNotFoundException>(() => ProjectLoader.Find(builtinAsm, "x", "nonexistent_plugin.dll", Path.GetTempPath()));
            Assert.Throws<Exception>(() => ProjectLoader.Find(builtinAsm, "unknown_project_id"));
        }

        [Fact]
        public void AtomicOpsDtosSerializeToAsciiSafeSnakeCaseJson()
        {
            var inspect = new InspectResult
            {
                Ok = true,
                File = "models/P2-001_多特征参数台阶块.SLDPRT",
                Kind = "part",
                Configuration = "Base",
                BodyCount = 1,
                VolumeMm3 = 119734.351,
                Holes = new List<InspectHoleInfo> { new InspectHoleInfo { StartMm = new[] { 0.0, 0, 0 }, EndMm = new[] { 0.0, 0, 34 }, RadiusMm = 5, DiameterMm = 10 } },
            };
            string json = AtomicOps.ToJson(inspect);
            // 纯 ASCII 转义: 即使在 GBK (CP936) PowerShell 管道中也绝不乱码
            Assert.True(json.All(c => c <= 0x7F));
            using var doc = JsonDocument.Parse(json);
            Assert.True(doc.RootElement.GetProperty("ok").GetBoolean());
            Assert.Equal("models/P2-001_多特征参数台阶块.SLDPRT", doc.RootElement.GetProperty("file").GetString());
            Assert.Equal(1, doc.RootElement.GetProperty("body_count").GetInt32());
            Assert.Equal(10.0, doc.RootElement.GetProperty("holes")[0].GetProperty("diameter_mm").GetDouble(), 6);
        }

        [Fact]
        public void ConvertDimensionValueMapsParamTypesCorrectly()
        {
            var lin = AtomicOps.ConvertDimensionValue(0.1, 0);   // swDimensionParamTypeDoubleLinear
            Assert.Equal(100.0, lin.Value, 6);
            Assert.Equal("mm", lin.Unit);

            var ang = AtomicOps.ConvertDimensionValue(Math.PI / 4.0, 1);  // swDimensionParamTypeDoubleAngular
            Assert.Equal(45.0, ang.Value, 6);
            Assert.Equal("deg", ang.Unit);

            var cnt = AtomicOps.ConvertDimensionValue(4.0, 2);   // swDimensionParamTypeInteger
            Assert.Equal(4.0, cnt.Value, 6);
            Assert.Equal("count", cnt.Unit);
        }
    }
}
