using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using CadKernel;
using CadLibrary;
using SolidWorks.Interop.sldworks;

namespace CadProjects.Phase2Showcase
{
    /// <summary>
    /// 阶段二新建模与出图原语综合回归样例:
    /// P2-001 多特征参数台阶块 (Parameters 多特征命名 + SetEquation/BindDimension + Sk.OnFace/Circ3D + ChamferCircles + DrawingSpec.ExtraDims)
    /// P2-002 偏心圆阵与偏移镜像板 (Features.AxisFromCylinder + PatternFeatures.Circular + Sw.Plane 偏移面 + PatternFeatures.Mirror)
    /// P2-003 90°扫掠弯管 (Sk.FinishSketch + Features.Sweep 凸台扫掠)
    /// P2-004 矩形变径放样段 (Sk.FinishSketch + Features.Loft 多截面放样)
    /// P2-005 抽壳倒角罩壳 (Features.FindPlanarFace + Features.Shell + Features.FaceEdges + Features.ChamferEdges)
    /// P2-006 中齿数直齿轮 (Gears.External z=36 消除死区 + DrawingSpec 结构化车削/公差/参数表)
    /// 全部解析期望仅由输入参数与解析公式给出, 不取本次测量值。
    /// </summary>
    public sealed class Phase2ShowcaseProject : CadProject
    {
        internal const string AssemblyName = "P2-000_阶段二新原语样例.SLDASM";
        static readonly string[] Names = { "多特征参数台阶块", "偏心圆阵与偏移镜像板", "90度扫掠弯管", "矩形变径放样段", "抽壳倒角罩壳", "中齿数直齿轮" };
        static readonly string[] Keys =
        {
            "base_init_w_mm", "base_final_w_mm", "base_h_mm", "base_d_mm", "step_w_mm", "step_h_mm", "step_hole_d_mm", "step_hole_chamfer_mm",
            "plate_w_mm", "plate_h_mm", "plate_d_mm", "ecc_x_mm", "ref_hole_d_mm", "pcd_r_mm", "circ_hole_d_mm", "circ_count",
            "mirror_plane_x_mm", "mirror_seed_x_mm", "mirror_seed_y_mm", "mirror_hole_d_mm",
            "sweep_l1_mm", "sweep_l2_mm", "sweep_bend_r_mm", "sweep_od_mm", "sweep_id_mm",
            "loft_bottom_w_mm", "loft_bottom_h_mm", "loft_top_w_mm", "loft_top_h_mm", "loft_h_mm",
            "box_w_mm", "box_d_mm", "box_h_mm", "shell_t_mm", "box_chamfer_mm",
            "gear_z", "gear_m_mm", "gear_b_mm", "gear_bore_d_mm", "gear_backlash_mm",
        };

        internal Phase2Plan Plan { get; private set; } = new Phase2Plan();

        public override string Id { get { return "phase2_showcase"; } }
        public override string Description { get { return "阶段二通用参数/阵列/倒角/扫掠/放样/抽壳/中齿数齿轮与结构化出图样例"; } }
        public override IEnumerable<string> KnownParams { get { return Keys; } }

        internal static string PartName(int index) { return "P2-00" + (index + 1) + "_" + Names[index] + ".SLDPRT"; }

        public override List<string> Validate()
        {
            Plan = new Phase2Plan
            {
                BaseInitW = Input.Num("base_init_w_mm", 80),
                BaseFinalW = Input.Num("base_final_w_mm", 100),
                BaseH = Input.Num("base_h_mm", 50),
                BaseD = Input.Num("base_d_mm", 20),
                StepW = Input.Num("step_w_mm", 30),
                StepH = Input.Num("step_h_mm", 15),
                StepHoleD = Input.Num("step_hole_d_mm", 10),
                StepHoleChamfer = Input.Num("step_hole_chamfer_mm", 1.0),

                PlateW = Input.Num("plate_w_mm", 120),
                PlateH = Input.Num("plate_h_mm", 60),
                PlateD = Input.Num("plate_d_mm", 20),
                EccX = Input.Num("ecc_x_mm", -30),
                RefHoleD = Input.Num("ref_hole_d_mm", 8),
                PcdR = Input.Num("pcd_r_mm", 16),
                CircHoleD = Input.Num("circ_hole_d_mm", 4),
                CircCount = Input.Int("circ_count", 4),
                MirrorPlaneX = Input.Num("mirror_plane_x_mm", 10),
                MirrorSeedX = Input.Num("mirror_seed_x_mm", 25),
                MirrorSeedY = Input.Num("mirror_seed_y_mm", 12),
                MirrorHoleD = Input.Num("mirror_hole_d_mm", 6),

                SweepL1 = Input.Num("sweep_l1_mm", 40),
                SweepL2 = Input.Num("sweep_l2_mm", 30),
                SweepBendR = Input.Num("sweep_bend_r_mm", 30),
                SweepOd = Input.Num("sweep_od_mm", 16),
                SweepId = Input.Num("sweep_id_mm", 10),

                LoftBottomW = Input.Num("loft_bottom_w_mm", 60),
                LoftBottomH = Input.Num("loft_bottom_h_mm", 40),
                LoftTopW = Input.Num("loft_top_w_mm", 30),
                LoftTopH = Input.Num("loft_top_h_mm", 20),
                LoftH = Input.Num("loft_h_mm", 50),

                BoxW = Input.Num("box_w_mm", 80),
                BoxD = Input.Num("box_d_mm", 60),
                BoxH = Input.Num("box_h_mm", 40),
                ShellT = Input.Num("shell_t_mm", 4),
                BoxChamfer = Input.Num("box_chamfer_mm", 2),

                GearZ = Input.Int("gear_z", 36),
                GearM = Input.Num("gear_m_mm", 2.0),
                GearB = Input.Num("gear_b_mm", 16),
                GearBoreD = Input.Num("gear_bore_d_mm", 20),
                GearBacklash = Input.Num("gear_backlash_mm", 0.10),
            };
            return Plan.Validate();
        }

        public override IEnumerable<string> ModelFiles()
        {
            return Enumerable.Range(0, 6).Select(PartName).Concat(new[] { AssemblyName });
        }

        public override void Prepare()
        {
            Cat.ProjectName = Title;
            Cat.Version = "V1.0";
        }

        public override void BuildParts()
        {
            var gearSegs = Gears.External(Plan.GearZ, Plan.GearM, out GearInfo gi, backlash: Plan.GearBacklash);
            double stepLeftFromLeft = (Plan.BaseFinalW - Plan.StepW) / 2.0;

            Cat.Make(new Part
            {
                Id = "P2_1", Code = "P2-001", Name = Names[0], Mat = Mat.C45, Color = Col.Blue,
                Spec = FormattableString.Invariant($"{Plan.BaseFinalW:0.###}×{Plan.BaseH:0.###}×{Plan.BaseD + Plan.StepH:0.###} 台阶块"),
                Drawing = new DrawingSpec
                {
                    Type = "plate",
                    Notes = new List<string>
                    {
                        "尺寸单位 mm。",
                        FormattableString.Invariant($"顶面中心孔口倒角 C{Plan.StepHoleChamfer:0.###}×45°。"),
                    },
                    ExtraDims = new List<FeatureDimHint>
                    {
                        new FeatureDimHint { View = "main", Orientation = "H", FromMm = stepLeftFromLeft, ToMm = stepLeftFromLeft + Plan.StepW, OffsetMm = 12 },
                        new FeatureDimHint { View = "side", Orientation = "H", FromMm = 0, ToMm = Plan.BaseD, OffsetMm = 12 },
                    },
                },
            }, BuildStepBlock);

            Cat.Make(new Part
            {
                Id = "P2_2", Code = "P2-002", Name = Names[1], Mat = Mat.S304, Color = Col.Green,
                Spec = FormattableString.Invariant($"{Plan.PlateW:0.###}×{Plan.PlateH:0.###}×{Plan.PlateD:0.###}"),
                Drawing = new DrawingSpec
                {
                    Type = "plate",
                    Notes = new List<string>
                    {
                        "尺寸单位 mm。",
                        FormattableString.Invariant($"{Plan.CircCount}×Φ{Plan.CircHoleD:0.###} 均布于 ({Plan.EccX:0.###},0) Φ{2 * Plan.PcdR:0.###} 节圆；2×Φ{Plan.MirrorHoleD:0.###} 关于 X={Plan.MirrorPlaneX:0.###} 对称。"),
                    },
                },
            }, BuildEccentricMirrorPlate);

            Cat.Make(new Part
            {
                Id = "P2_3", Code = "P2-003", Name = Names[2], Mat = Mat.S304, Color = Col.Sus,
                Spec = FormattableString.Invariant($"Ø{Plan.SweepOd:0.###}×{(Plan.SweepOd - Plan.SweepId) / 2:0.###} R{Plan.SweepBendR:0.###} 90°弯管"),
                Drawing = new DrawingSpec
                {
                    Type = "plate",
                    MainNormal = "Y+",
                    Notes = new List<string>
                    {
                        "尺寸单位 mm。",
                        FormattableString.Invariant($"弯管中心线弯曲半径 R{Plan.SweepBendR:0.###}，外径 Φ{Plan.SweepOd:0.###}，内径 Φ{Plan.SweepId:0.###}。"),
                    },
                },
            }, BuildSweepElbow);

            Cat.Make(new Part
            {
                Id = "P2_4", Code = "P2-004", Name = Names[3], Mat = Mat.AL, Color = Col.Yellow,
                Spec = FormattableString.Invariant($"{Plan.LoftBottomW:0.###}×{Plan.LoftBottomH:0.###} → {Plan.LoftTopW:0.###}×{Plan.LoftTopH:0.###}, H={Plan.LoftH:0.###}"),
                Drawing = new DrawingSpec
                {
                    Type = "plate",
                    Notes = new List<string>
                    {
                        "尺寸单位 mm。",
                        "上下端面平行，矩形变径放样。",
                    },
                },
            }, BuildLoftTransition);

            Cat.Make(new Part
            {
                Id = "P2_5", Code = "P2-005", Name = Names[4], Mat = Mat.AL, Color = Col.Grey,
                Spec = FormattableString.Invariant($"{Plan.BoxW:0.###}×{Plan.BoxD:0.###}×{Plan.BoxH:0.###}, t={Plan.ShellT:0.###}"),
                Drawing = new DrawingSpec
                {
                    Type = "plate",
                    Notes = new List<string>
                    {
                        "尺寸单位 mm。",
                        FormattableString.Invariant($"顶部开口等壁厚抽壳 t={Plan.ShellT:0.###} mm，底面外轮廓倒角 C{Plan.BoxChamfer:0.###}×45°。"),
                    },
                },
            }, BuildShelledHousing);

            Cat.Make(new Part
            {
                Id = "P2_6", Code = "P2-006", Name = Names[5], Mat = Mat.S4340, Color = Col.Orange,
                Spec = FormattableString.Invariant($"z={Plan.GearZ} m={Plan.GearM:0.###} α=20° b={Plan.GearB:0.###} 孔 Ø{Plan.GearBoreD:0.###}"),
                Drawing = new DrawingSpec
                {
                    Type = "turn",
                    Fits = new Dictionary<double, string> { { Plan.GearBoreD, "H7" } },
                    TurnDiameters = new List<double> { Plan.GearBoreD },
                    Notes = new List<string>
                    {
                        "齿轮精度 GB/T 10095.1-2008 7级，压力角 α=20°。",
                        FormattableString.Invariant($"齿侧法向侧隙按分度圆弧长 j_t={Plan.GearBacklash:0.###} mm 减薄。"),
                    },
                    ParamTable = new List<string[]>
                    {
                        new[] { "齿数 z", Plan.GearZ.ToString(CultureInfo.InvariantCulture) },
                        new[] { "模数 m", Plan.GearM.ToString("0.###", CultureInfo.InvariantCulture) + " mm" },
                        new[] { "分度圆 d", (2 * gi.R).ToString("0.##", CultureInfo.InvariantCulture) + " mm" },
                        new[] { "基圆 d_b", (2 * gi.Rb).ToString("0.##", CultureInfo.InvariantCulture) + " mm" },
                        new[] { "齿顶圆 d_a", (2 * gi.Ra).ToString("0.##", CultureInfo.InvariantCulture) + " mm" },
                        new[] { "齿根圆 d_f", (2 * gi.Rf).ToString("0.##", CultureInfo.InvariantCulture) + " mm" },
                    },
                },
            }, m => BuildMidTeethGear(m, gearSegs));
        }

        void BuildStepBlock(ModelDoc2 m)
        {
            Parameters.RenameSingleConfiguration(m);
            Parameters.Block(m, Plan.BaseInitW, Plan.BaseH, Plan.BaseD,
                sketchName: "BaseSk", featureName: "BaseBoss", widthDim: "BaseW", heightDim: "BaseH", depthDim: "BaseD");
            Parameters.Block(m, Plan.StepW, Plan.BaseH, Plan.StepH,
                sketchName: "StepSk", featureName: "StepBoss", widthDim: "StepW", heightDim: "StepH", depthDim: "StepD",
                plane: 0, planeOffsetMm: Plan.BaseD, dir: 1, merge: true);
            Parameters.SetEquation(m, "MainWidth", Plan.BaseFinalW);
            Parameters.BindDimension(m, Parameters.DimensionName("BaseW", "BaseSk"), "MainWidth");
            Face2 topFace = Features.FindPlanarFace(m, 'Z', Plan.BaseD + Plan.StepH, normalSign: 1);
            Sk.OnFace(m, topFace).Circ3D(0, 0, Plan.BaseD + Plan.StepH, Plan.StepHoleD).CutThru(0).Name = "顶面中心孔";
            Features.ChamferCircles(m, new[] { new[] { 0.0, 0.0, Plan.BaseD + Plan.StepH, Plan.StepHoleD / 2.0 } }, Plan.StepHoleChamfer, 45, "孔口倒角");
            Parameters.Rebuild(m);
            Parameters.AssertVolume(m, Plan.StepBlockVolume);
        }

        void BuildEccentricMirrorPlate(ModelDoc2 m)
        {
            Parameters.RenameSingleConfiguration(m);
            Parameters.Block(m, Plan.PlateW, Plan.PlateH, Plan.PlateD,
                sketchName: "PlateSk", featureName: "PlateBoss");
            Sk.XY(m, Plan.PlateD).Circ(Plan.EccX, 0, Plan.RefHoleD).CutThru(0).Name = "偏心基准孔";
            Feature eccAxis = Features.AxisFromCylinder(m, 'Z', Plan.EccX, 0, Plan.RefHoleD / 2.0, "EccAxis");
            Feature cSeed = Sk.XY(m, Plan.PlateD).Circ(Plan.EccX + Plan.PcdR, 0, Plan.CircHoleD).CutThru(0);
            cSeed.Name = "偏心圆阵种子孔";
            PatternFeatures.Circular(m, new[] { cSeed }, eccAxis, Plan.CircCount, 360.0, equalSpacing: true, name: "偏心圆周孔阵", expectedBodies: 1);
            Feature mSeed = Sk.XY(m, Plan.PlateD).Circ(Plan.MirrorSeedX, Plan.MirrorSeedY, Plan.MirrorHoleD).CutThru(0);
            mSeed.Name = "偏移镜像种子孔";
            Feature offsetPlane = Sw.Plane(m, 2, Plan.MirrorPlaneX);
            offsetPlane.Name = "偏移镜像面";
            PatternFeatures.Mirror(m, new[] { mSeed }, offsetPlane, name: "偏移平面镜像孔", expectedBodies: 1);
            Parameters.Rebuild(m);
            Parameters.AssertVolume(m, Plan.EccentricPlateVolume);
        }

        void BuildSweepElbow(ModelDoc2 m)
        {
            Parameters.RenameSingleConfiguration(m);
            double xTurn = Plan.SweepL1, rBend = Plan.SweepBendR;
            Feature path = Sk.XZ(m, 0)
                .Line(0, 0, xTurn, 0)
                .Arc(xTurn, rBend, xTurn, 0, xTurn + rBend, rBend)
                .Line(xTurn + rBend, rBend, xTurn + rBend, rBend + Plan.SweepL2)
                .FinishSketch("SweepPath");
            Feature profile = Sk.YZ(m, 0)
                .Circ(0, 0, Plan.SweepOd)
                .Circ(0, 0, Plan.SweepId)
                .FinishSketch("SweepProfile");
            Features.Sweep(m, profile, path, cut: false, merge: true, name: "弯管扫掠");
            Parameters.Rebuild(m);
            Parameters.AssertVolume(m, Plan.SweepElbowVolume);
        }

        void BuildLoftTransition(ModelDoc2 m)
        {
            Parameters.RenameSingleConfiguration(m);
            Feature bottom = Sk.XY(m, 0).RectC(0, 0, Plan.LoftBottomW, Plan.LoftBottomH).FinishSketch("LoftBottom");
            Feature top = Sk.XY(m, Plan.LoftH).RectC(0, 0, Plan.LoftTopW, Plan.LoftTopH).FinishSketch("LoftTop");
            Features.Loft(m, new[] { bottom, top }, merge: true, closed: false, name: "变径放样");
            Parameters.Rebuild(m);
            Parameters.AssertVolume(m, Plan.LoftVolume);
        }

        void BuildShelledHousing(ModelDoc2 m)
        {
            Parameters.RenameSingleConfiguration(m);
            Sk.XY(m, 0).RectC(0, 0, Plan.BoxW, Plan.BoxD).Ext(Plan.BoxH, 1).Name = "箱体毛坯";
            Face2 topFace = Features.FindPlanarFace(m, 'Z', Plan.BoxH, normalSign: 1);
            Features.Shell(m, new[] { topFace }, Plan.ShellT, outward: false, name: "箱体抽壳");
            Face2 bottomFace = Features.FindPlanarFace(m, 'Z', 0, normalSign: -1);
            var bottomEdges = Features.FaceEdges(bottomFace);
            Features.ChamferEdges(m, bottomEdges, Plan.BoxChamfer, 45, "底边倒角");
            Parameters.Rebuild(m);
            Parameters.AssertVolume(m, Plan.ShelledHousingVolume);
        }

        void BuildMidTeethGear(ModelDoc2 m, List<GearSeg> segs)
        {
            Parameters.RenameSingleConfiguration(m);
            Gears.Draw(Sk.XY(m, 0), segs).Ext(Plan.GearB, 1).Name = "渐开线直齿轮";
            Sk.XY(m, Plan.GearB).Circ(0, 0, Plan.GearBoreD).CutThru(0).Name = "中心孔";
            Features.AxisFromPlanes(m, 1, 2, "GearAxis");
            Parameters.Rebuild(m);
            Parameters.AssertVolume(m, Plan.GearVolume, toleranceMm3: Plan.GearVolumeTolMm3);
        }

        public override List<AsmTarget> BuildAssemblies()
        {
            var assembly = new AsmBuild(Path.Combine(Run.Models, AssemblyName));
            double gearOd = Plan.GearM * (Plan.GearZ + 2);
            double sweepSpanX = Plan.SweepL1 + Plan.SweepBendR + Plan.SweepOd / 2.0;
            double maxX = new[] { Plan.BaseFinalW, Plan.PlateW, sweepSpanX, Plan.LoftBottomW, Plan.BoxW, gearOd }.Max();
            double maxY = new[] { Plan.BaseH, Plan.PlateH, Plan.SweepOd, Plan.LoftBottomH, Plan.BoxD, gearOd }.Max();
            double pitchX = maxX + 60;
            double pitchY = maxY + 60;

            assembly.Add(Cat.P("P2_1"), 0, 0, 0);
            assembly.Add(Cat.P("P2_2"), pitchX, 0, 0);
            assembly.Add(Cat.P("P2_3"), 2 * pitchX - (Plan.SweepL1 + Plan.SweepBendR) / 2.0, 0, Plan.SweepOd / 2.0);
            assembly.Add(Cat.P("P2_4"), 0, pitchY, 0);
            assembly.Add(Cat.P("P2_5"), pitchX, pitchY, 0);
            assembly.Add(Cat.P("P2_6"), 2 * pitchX, pitchY, 0);

            string path = assembly.Build();
            Cat.Reg["P2_ASM"] = path;
            return new List<AsmTarget> { new AsmTarget { Path = path, Main = true } };
        }

        public override void ExtraChecks(List<AsmTarget> targets)
        {
            var expected = MakeExpectations();
            var failures = new List<string>();
            foreach (var part in expected.Parts)
                foreach (var configuration in part.Configurations)
                {
                    try
                    {
                        Parameters.CheckSavedPart(
                            Path.Combine(Run.Dir, part.File),
                            configuration.Name,
                            configuration.VolumeM3.Value * 1e9,
                            configuration.Dimensions.ToDictionary(d => d.FullName, d => d.ValueM.Value / Sw.MM),
                            configuration.VolumeToleranceM3.Value * 1e9);
                    }
                    catch (Exception ex) { failures.Add(Path.GetFileName(part.File) + "/" + configuration.Name + ": " + ex.Message); }
                }

            // 额外核对结构化出图元数据 _DRW_META 持久化
            try
            {
                Sw.CloseAll();
                ModelDoc2 p1 = Sw.Open(Cat.P("P2_1"));
                try
                {
                    var spec1 = DrawingSpec.FromModel(p1);
                    if (spec1.ExtraDims == null || spec1.ExtraDims.Count != 2)
                        failures.Add("P2-001 _DRW_META.extra_dims 数量不符");
                }
                finally { Sw.Close(p1); }

                ModelDoc2 p6 = Sw.Open(Cat.P("P2_6"));
                try
                {
                    var spec6 = DrawingSpec.FromModel(p6);
                    if (spec6.Type != "turn" || spec6.Fits == null || !spec6.Fits.TryGetValue(Plan.GearBoreD, out string fit) || fit != "H7")
                        failures.Add("P2-006 _DRW_META 车削公差属性不符");
                }
                finally { Sw.Close(p6); }
            }
            catch (Exception ex) { failures.Add("_DRW_META 读回异常: " + ex.Message); }

            Run.Check("阶段二新原语解析校核", failures.Count == 0,
                failures.Count == 0 ? "6 个样例零件解析体积、具名尺寸与结构化出图属性全部一致" : string.Join("; ", failures));
        }

        public override void WriteVerificationExpectations()
        {
            Verification.SaveExpectations(Run.Dir, MakeExpectations());
        }

        internal VerifyExpectations MakeExpectations()
        {
            var result = new VerifyExpectations();
            VerifyDimension Dim(string name, double mm, string owner)
            {
                return new VerifyDimension { FullName = Parameters.DimensionName(name, owner), ValueM = mm * Sw.MM, ToleranceM = 1e-9 };
            }
            VerifyHole Hole(double x, double y, double z0, double z1, double r)
            {
                return new VerifyHole
                {
                    StartM = new[] { x * Sw.MM, y * Sw.MM, z0 * Sw.MM },
                    EndM = new[] { x * Sw.MM, y * Sw.MM, z1 * Sw.MM },
                    RadiusM = r * Sw.MM,
                };
            }
            void AddPart(int index, VerifyConfiguration cfg)
            {
                result.Parts.Add(new VerifyPart { File = "models/" + PartName(index), Configurations = new List<VerifyConfiguration> { cfg } });
            }

            // P2-001: 多特征参数台阶块 (孔口 C1 倒角后圆柱孔壁为 Z=0..base_d+step_h-c)
            AddPart(0, new VerifyConfiguration
            {
                Name = "Base",
                BodyCount = 1,
                VolumeM3 = Plan.StepBlockVolume * 1e-9,
                VolumeToleranceM3 = 1e-12,
                Oracle = "base_final_w×base_h×base_d + step_w×base_h×step_h - πr²(base_d+step_h) - πc²(r+c/3) (mm³); 中心孔圆柱段 Z=0..base_d+step_h-c",
                Dimensions = new List<VerifyDimension>
                {
                    Dim("BaseW", Plan.BaseFinalW, "BaseSk"),
                    Dim("BaseH", Plan.BaseH, "BaseSk"),
                    Dim("BaseD", Plan.BaseD, "BaseBoss"),
                    Dim("StepW", Plan.StepW, "StepSk"),
                    Dim("StepH", Plan.BaseH, "StepSk"),
                    Dim("StepD", Plan.StepH, "StepBoss"),
                },
                Holes = new List<VerifyHole> { Hole(0, 0, 0, Plan.BaseD + Plan.StepH - Plan.StepHoleChamfer, Plan.StepHoleD / 2.0) },
                HoleToleranceM = 1e-7,
            });

            // P2-002: 偏心圆阵与偏移镜像板 (7 个 Z 向直通孔)
            var plateHoles = new List<VerifyHole>
            {
                Hole(Plan.EccX, 0, 0, Plan.PlateD, Plan.RefHoleD / 2.0),
                Hole(Plan.MirrorSeedX, Plan.MirrorSeedY, 0, Plan.PlateD, Plan.MirrorHoleD / 2.0),
                Hole(2 * Plan.MirrorPlaneX - Plan.MirrorSeedX, Plan.MirrorSeedY, 0, Plan.PlateD, Plan.MirrorHoleD / 2.0),
            };
            for (int i = 0; i < Plan.CircCount; i++)
            {
                double a = 2 * Math.PI * i / Plan.CircCount;
                plateHoles.Add(Hole(Plan.EccX + Plan.PcdR * Math.Cos(a), Plan.PcdR * Math.Sin(a), 0, Plan.PlateD, Plan.CircHoleD / 2.0));
            }
            AddPart(1, new VerifyConfiguration
            {
                Name = "Base",
                BodyCount = 1,
                VolumeM3 = Plan.EccentricPlateVolume * 1e-9,
                VolumeToleranceM3 = 1e-12,
                Oracle = "plate_w×plate_h×plate_d - plate_d×π×(r_ref² + circ_count×r_c² + 2×r_m²) (mm³); 含偏心基准孔、圆阵孔与偏移镜像孔共 3+circ_count 个 Z 向通孔",
                Dimensions = new List<VerifyDimension>
                {
                    Dim("Width", Plan.PlateW, "PlateSk"),
                    Dim("Height", Plan.PlateH, "PlateSk"),
                    Dim("Depth", Plan.PlateD, "PlateBoss"),
                },
                Holes = plateHoles,
                HoleToleranceM = 1e-7,
            });

            // P2-003: 90°扫掠弯管 (弯曲空心管, 非 Z 向直通孔, Holes 置空)
            AddPart(2, new VerifyConfiguration
            {
                Name = "Base",
                BodyCount = 1,
                VolumeM3 = Plan.SweepElbowVolume * 1e-9,
                VolumeToleranceM3 = 1e-12,
                Oracle = "Pappus 质心定理: π(R_o² - R_i²)(L1 + L2 + π·R_bend/2) (mm³)",
                Dimensions = new List<VerifyDimension>(),
                Holes = null,
            });

            // P2-004: 矩形变径放样段 (0 孔)
            AddPart(3, new VerifyConfiguration
            {
                Name = "Base",
                BodyCount = 1,
                VolumeM3 = Plan.LoftVolume * 1e-9,
                VolumeToleranceM3 = 1e-12,
                Oracle = "矩形棱台精确积分: (H/6)(2·bW·bH + bW·tH + tW·bH + 2·tW·tH) (mm³); 无孔",
                Dimensions = new List<VerifyDimension>(),
                Holes = new List<VerifyHole>(),
                HoleToleranceM = 1e-7,
            });

            // P2-005: 抽壳倒角罩壳 (0 孔)
            AddPart(4, new VerifyConfiguration
            {
                Name = "Base",
                BodyCount = 1,
                VolumeM3 = Plan.ShelledHousingVolume * 1e-9,
                VolumeToleranceM3 = 1e-12,
                Oracle = "W·D·H - (W-2t)(D-2t)(H-t) - (W+D)c² + (4/3)c³ (mm³); 无孔",
                Dimensions = new List<VerifyDimension>(),
                Holes = new List<VerifyHole>(),
                HoleToleranceM = 1e-7,
            });

            // P2-006: 中齿数直齿轮 z=36 m=2 (齿廓含部分圆弧齿根过渡面, 非纯 Z 向整圆孔零件, Holes 置空)
            AddPart(5, new VerifyConfiguration
            {
                Name = "Base",
                BodyCount = 1,
                VolumeM3 = Plan.GearVolume * 1e-9,
                VolumeToleranceM3 = Plan.GearVolumeTolMm3 * 1e-9,
                Oracle = "(Green 定理解析齿廓面积 - π·r_bore²) × gear_b (mm³); 样条插值允差 10 mm³ (~0.017%)",
                Dimensions = new List<VerifyDimension>(),
                Holes = null,
            });

            result.Steps.Add(new VerifyStep
            {
                File = "exports/" + Path.ChangeExtension(AssemblyName, ".step"),
                BodyCount = 6,
                VolumeM3 = Plan.AssemblyVolume * 1e-9,
                VolumeToleranceM3 = (Plan.GearVolumeTolMm3 + 1.0) * 1e-9,
                Oracle = "6 个互不重叠零件 Base 配置解析体积相加, 不使用本次测量值",
            });
            return result;
        }
    }

    /// <summary>阶段二综合样例纯参数与解析期望, 完全独立于 CAD 测量。</summary>
    internal sealed class Phase2Plan
    {
        public double BaseInitW = 80, BaseFinalW = 100, BaseH = 50, BaseD = 20, StepW = 30, StepH = 15, StepHoleD = 10, StepHoleChamfer = 1.0;
        public double PlateW = 120, PlateH = 60, PlateD = 20, EccX = -30, RefHoleD = 8, PcdR = 16, CircHoleD = 4;
        public int CircCount = 4;
        public double MirrorPlaneX = 10, MirrorSeedX = 25, MirrorSeedY = 12, MirrorHoleD = 6;
        public double SweepL1 = 40, SweepL2 = 30, SweepBendR = 30, SweepOd = 16, SweepId = 10;
        public double LoftBottomW = 60, LoftBottomH = 40, LoftTopW = 30, LoftTopH = 20, LoftH = 50;
        public double BoxW = 80, BoxD = 60, BoxH = 40, ShellT = 4, BoxChamfer = 2;
        public int GearZ = 36;
        public double GearM = 2.0, GearB = 16, GearBoreD = 20, GearBacklash = 0.10;
        public double GearVolumeTolMm3 = 10.0;

        public double StepBlockVolume
        {
            get
            {
                double r = StepHoleD / 2.0, c = StepHoleChamfer;
                return BaseFinalW * BaseH * BaseD + StepW * BaseH * StepH
                     - Math.PI * r * r * (BaseD + StepH)
                     - Math.PI * c * c * (r + c / 3.0);
            }
        }

        public double EccentricPlateVolume
        {
            get
            {
                double rRef = RefHoleD / 2.0, rCirc = CircHoleD / 2.0, rMir = MirrorHoleD / 2.0;
                return PlateW * PlateH * PlateD - PlateD * Math.PI * (rRef * rRef + CircCount * rCirc * rCirc + 2 * rMir * rMir);
            }
        }

        public double SweepElbowVolume
        {
            get
            {
                double ro = SweepOd / 2.0, ri = SweepId / 2.0;
                return Math.PI * (ro * ro - ri * ri) * (SweepL1 + SweepL2 + 0.5 * Math.PI * SweepBendR);
            }
        }

        public double LoftVolume
        {
            get
            {
                return (LoftH / 6.0) * (2 * LoftBottomW * LoftBottomH + LoftBottomW * LoftTopH + LoftTopW * LoftBottomH + 2 * LoftTopW * LoftTopH);
            }
        }

        public double ShelledHousingVolume
        {
            get
            {
                double outer = BoxW * BoxD * BoxH;
                double cavity = (BoxW - 2 * ShellT) * (BoxD - 2 * ShellT) * (BoxH - ShellT);
                double chamfer = (BoxW + BoxD) * BoxChamfer * BoxChamfer - (4.0 / 3.0) * BoxChamfer * BoxChamfer * BoxChamfer;
                return outer - cavity - chamfer;
            }
        }

        public double GearVolume
        {
            get
            {
                var segs = Gears.External(GearZ, GearM, out GearInfo gi, backlash: GearBacklash);
                double profileArea = AnalyticGearProfileArea(segs, gi.Rb);
                double boreArea = Math.PI * (GearBoreD / 2.0) * (GearBoreD / 2.0);
                return (profileArea - boreArea) * GearB;
            }
        }

        public double AssemblyVolume
        {
            get { return StepBlockVolume + EccentricPlateVolume + SweepElbowVolume + LoftVolume + ShelledHousingVolume + GearVolume; }
        }

        /// <summary>
        /// 用 Green 定理精确计算 Gears.External 闭合齿廓面积 (mm²):
        /// 直线与圆弧采用精确解析公式, 渐开线样条段采用精确极坐标积分 (1/6)·rb²·|t1³ - t0³|。
        /// </summary>
        internal static double AnalyticGearProfileArea(IReadOnlyList<GearSeg> segs, double rb)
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
                    double a1 = Math.Atan2(dy1, dx1);
                    double a2 = Math.Atan2(seg.P2[1] - seg.C[1], seg.P2[0] - seg.C[0]);
                    double da = a2 - a1;
                    if (seg.Dir > 0)
                    {
                        while (da <= 0) da += 2 * Math.PI;
                        while (da > 2 * Math.PI) da -= 2 * Math.PI;
                    }
                    else
                    {
                        while (da >= 0) da -= 2 * Math.PI;
                        while (da < -2 * Math.PI) da += 2 * Math.PI;
                    }
                    sum += 0.5 * (seg.C[0] * (seg.P2[1] - seg.P1[1]) - seg.C[1] * (seg.P2[0] - seg.P1[0]) + r * r * da);
                }
                else if (seg.Kind == 'S')
                {
                    // 渐开线极坐标积分: r(t) = rb·sqrt(1+t²), dθ/dt = ±t²/(1+t²) ⇒ (1/2)∫r²dθ = (1/6)·rb²·|t1³ - t0³|
                    double[] p0 = seg.Pts[0], p1 = seg.Pts[seg.Pts.Count - 1];
                    double r0 = Math.Sqrt(p0[0] * p0[0] + p0[1] * p0[1]);
                    double r1 = Math.Sqrt(p1[0] * p1[0] + p1[1] * p1[1]);
                    double t0 = Math.Sqrt(Math.Max(0.0, (r0 / rb) * (r0 / rb) - 1.0));
                    double t1 = Math.Sqrt(Math.Max(0.0, (r1 / rb) * (r1 / rb) - 1.0));
                    sum += (rb * rb / 6.0) * Math.Abs(t1 * t1 * t1 - t0 * t0 * t0);
                }
            }
            return sum;
        }

        public List<string> Validate()
        {
            var issues = new List<string>();
            foreach (double v in new[]
            {
                BaseInitW, BaseFinalW, BaseH, BaseD, StepW, StepH, StepHoleD, StepHoleChamfer,
                PlateW, PlateH, PlateD, RefHoleD, PcdR, CircHoleD, MirrorHoleD,
                SweepL1, SweepL2, SweepBendR, SweepOd, SweepId,
                LoftBottomW, LoftBottomH, LoftTopW, LoftTopH, LoftH,
                BoxW, BoxD, BoxH, ShellT, BoxChamfer,
                GearM, GearB, GearBoreD,
            })
                if (!double.IsFinite(v) || v <= 0) issues.Add("所有几何尺寸须为有限正数");
            if (!double.IsFinite(EccX) || !double.IsFinite(MirrorPlaneX) || !double.IsFinite(MirrorSeedX) || !double.IsFinite(MirrorSeedY) || !double.IsFinite(GearBacklash) || GearBacklash < 0)
                issues.Add("坐标与侧隙参数须有限且侧隙非负");
            if (issues.Count > 0) return issues;

            // P2-001 约束
            if (BaseInitW == BaseFinalW) issues.Add("台阶块方程前后宽度须不同");
            if (StepW >= Math.Min(BaseInitW, BaseFinalW)) issues.Add("台阶宽须小于底座初值与终值宽度");
            if (StepHoleD + 2 * StepHoleChamfer >= Math.Min(StepW, BaseH)) issues.Add("中心孔含倒角须完整落在台阶顶面内");
            if (StepHoleChamfer >= StepH) issues.Add("孔口倒角须小于台阶高度");

            // P2-002 约束
            if (CircCount < 2 || CircCount > 12) issues.Add("偏心圆阵孔数须为 2~12");
            double rRef = RefHoleD / 2.0, rCirc = CircHoleD / 2.0, rMir = MirrorHoleD / 2.0;
            if (PcdR <= rRef + rCirc || rCirc >= PcdR * Math.Sin(Math.PI / CircCount)) issues.Add("偏心圆阵孔与基准孔或邻孔干涉");
            if (EccX - PcdR - rCirc <= -PlateW / 2.0 || EccX + PcdR + rCirc >= PlateW / 2.0 || PcdR + rCirc >= PlateH / 2.0)
                issues.Add("偏心圆阵须完整落在板内");
            double mirX2 = 2 * MirrorPlaneX - MirrorSeedX;
            if (Math.Abs(MirrorSeedX - MirrorPlaneX) <= rMir) issues.Add("镜像两孔须互不相交");
            foreach (double mx in new[] { MirrorSeedX, mirX2 })
            {
                if (mx - rMir <= -PlateW / 2.0 || mx + rMir >= PlateW / 2.0 || Math.Abs(MirrorSeedY) + rMir >= PlateH / 2.0)
                    issues.Add("镜像孔须完整落在板内");
                if (Math.Sqrt((mx - EccX) * (mx - EccX) + MirrorSeedY * MirrorSeedY) <= PcdR + rCirc + rMir)
                    issues.Add("镜像孔须与偏心圆阵孔组保持间距");
            }

            // P2-003 约束
            if (SweepId >= SweepOd) issues.Add("弯管内径须小于外径");
            if (SweepBendR <= SweepOd / 2.0) issues.Add("弯管弯曲半径须大于外半径以防自交");

            // P2-005 约束
            if (2 * ShellT >= Math.Min(BoxW, BoxD) || ShellT >= BoxH) issues.Add("抽壳壁厚须小于箱体半宽与高度");
            if (BoxChamfer >= ShellT) issues.Add("底边倒角须小于抽壳壁厚");

            // P2-006 约束
            string gearErr = Gears.ExternalApplicable(GearZ, GearM);
            if (gearErr != null) issues.Add("中齿数齿轮不可用: " + gearErr);
            else
            {
                double rf = GearM * GearZ / 2.0 - 1.25 * GearM;
                if (GearBoreD / 2.0 >= rf - GearM) issues.Add("齿轮中心孔半径须留足齿根壁厚");
            }

            if (issues.Count == 0 && new[] { StepBlockVolume, EccentricPlateVolume, SweepElbowVolume, LoftVolume, ShelledHousingVolume, GearVolume, AssemblyVolume }
                .Any(v => !double.IsFinite(v) || v <= 1e-3))
                issues.Add("解析体积须有限且大于校核允差");

            return issues;
        }
    }
}
