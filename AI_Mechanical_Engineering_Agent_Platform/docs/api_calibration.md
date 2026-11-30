# SolidWorks API 标定手册

本机环境: SolidWorks 2023 (RevisionNumber 31.5.0)，GB 模板，第一角投影。这里记录**经实测标定**的 API 行为 —— 官方文档要么没写，要么写错了。内核代码按这些结论实现；新增或修改 COM 调用前先查本表，实测得到新结论后追加到对应小节，注明来源项目与日期。

来源缩写: **CFC** = CFC-650 铜箔清洗机 V2 (2026-09/10, 238 零件 / 39 装配 / 106 图)；**PG** = 行星齿轮减速器 (2026-09-24)；**旧平台** = AutoCADByAI V2.x (至 2026-10-09)。

**本平台未回归**：来源项目实测有效，但平台现有回归样例 (行星齿轮 6 件、M03 约 330 件、微波实验炉 229 件) 走不到这条路径 —— 大型装配体 (> 500 零部件)、整机总装 A0 图、出图途中的内存回收等只在清洗机整机上出现过。重构时对这些代码只做了移植，没有在平台上重新验证；第一个用到它们的设计跑通后去掉标记。

**REASW 新增参考与本机验证（2026-10-26）**：精选来源在 `references/reasw/index.json`, 仅含 R06/R07/R08 单配置/R12 的冻结源码片段、静态契约与帮助摘录。源版本为 SolidWorks 2023 SP05 / API31.5, PIA 31.5.0.52。REASW 的 20/21 历史案例及20工件/789检查不自动认证新内核实现; 静态声明、源码存在且场景通过、方法事件已观察、独立工件读回分开记录。本批能力另以本平台新建几何和独立副本完成验证。

| 本批能力 | 历史参考的限定范围 | 本平台实现与验证要求 |
|---|---|---|
| 完全约束与具名尺寸 | 固定圆心 + 直径驱动尺寸; 保存的单圆柱几何与尺寸读回 | `Parameters.ConstrainedCylinder / Block / ReadMm / SetMm`; 明确单位、草图状态、每次重新定位尺寸, 修改后读回尺寸/实体/解析体积 |
| 配置隔离 | 块体原配置80/Wide_Only100 的宽度与体积, 两配置保存重开 | `RenameSingleConfiguration / AddConfiguration / InConfiguration`; 实际配置核对, finally 恢复原配置; 不覆盖任意多配置模型 |
| 方程式 | `Add2` 单配置全局变量90→120mm并驱动Width; 多配置Add3更新仍失败 | `DriveSingleConfiguration`; 拒绝多配置路线, 不把表达式改变当作几何已经改变 |
| 线性阵列 | 直线边+圆形贯穿切除, 总数3、间距15mm | `PatternFeatures.LinearCut`; 方向边mark1、种子特征mark4, 选择及解析体积逐项核对 |
| 圆周阵列 | 原点Z轴圆柱面+圆形贯穿切除, 总数4、整周 | `PatternFeatures.CircularCut`; 圆柱面mark1、种子特征mark4; 历史是FeatureCircularPattern4, 不外推其它版本/范围 |
| 镜像 | 基准面镜像一个切除特征 | `PatternFeatures.MirrorCut`; 种子mark1、基准面mark2; 不覆盖实体或装配镜像 |

单配置 Add2 的通过不会关闭多配置 Add3 失败; HoleWizard5 仍无历史通过证据, 圆形放样35.5ppm差异未解释, REASW 工程图只读重开 `Dimension.FullName` 的 `RPC_E_SERVERFAULT` 与 Add-in 无回调问题也未解决。原生候选入口关联只供研究引用, 不调用私有地址。新增 `reasw_parametric_patterns --regression` 与 `cad verify` 的本轮结果应分别从新 qa/ 运行清单和复验报告读取。

本轮样例运行 `qa/20261026_171635_reg_reasw_parametric_patterns` 通过完整六阶段流水线和 7 张图纸审核; 独立复验 `qa/20261026_211807_verify_reasw_parametric_patterns/checks/verification.json` 为 PASSED: 6 个原生零件/7 个配置 + 1 份 STEP, 共 8 次观察, 哈希前后一致、正常退出、强制清理 0。本平台圆阵孔环半径为20 mm, 历史参考是15 mm; 独立复验只覆盖配置、具名尺寸、实体数和体积, 不把体积一致当作孔位也已独立验证。保留首轮种子识别拒绝、STEP 配置名误判及复验配置切换错误的失败目录。样例生成时一次 GetPolylines7 超时、M03 三次超时均由原有有限重画恢复; 根因未解决。

2026-11-01 CAD-07 原生孔位标定：新实例只读保存配置副本，枚举 `Body2.GetFaces()` 的圆柱面；`Surface.Evaluate(u,v,1,1)` 在本轮圆柱上实际返回 15 数，首三为模型坐标点、末三为曲面法向。`FaceInSurfaceSense()==true` 时反向后，与去除轴向分量的径向点积判断凹孔壁，不以该布尔量单独判孔，也不采用绘图中读不到仍当孔的宽松分支。孔口圆心/半径取 `Curve.CircleParams`，以 `GetCurveParams3` 的角跨度 2π 限定整圆，两个不同 Z 的圆边形成轴端点；不使用轴线上任意 origin.z 或近似包围盒。未覆盖的分裂圆柱面、非 Z 圆柱孔、缺失数据明确失败，不拼接同轴段或认证盲孔开口拓扑。

实测 `qa/20261101_180520_verify_reasw_parametric_patterns`：RS-001～003及Wide共4配置零孔，RS-004孔心(-25,0)/(-10,0)/(5,0) mm，RS-005孔心(±20,0)/(0,±20) mm，RS-006孔心(±15,5) mm；9孔半径2 mm、Z端点0/20 mm，匹配绝对允差1e-7 m。无序一一匹配可检出孔数、绝对孔心、间距、孔环/相位、镜像、孔径及端点差异。`qa/20261101_180736_verify_reasw_parametric_patterns` 保留只改错QA期望而未改体积/具名尺寸的三类负例，均仅在孔位匹配失败；两个独立实例均正常退出、强制清理0，源件/副本/期望哈希不变。当前不把STEP原有实体/体积复验或旧清单PASSED说成已覆盖孔位。

本轮兼容修正: Instant3D 的 GetTypeName2 返回 ICE 时, 按 [2023 官方文档](https://help.solidworks.com/2023/english/api/sldworksapi/solidworks.interop.sldworks~solidworks.interop.sldworks.ifeature~gettypename.html) 用 GetTypeName 取底层类型, 仍严格只接受 Cut; STEP 产品名可附精确的被引用配置名, 多配置须逐个出现, 不做前缀模糊匹配; 只读复验已激活配置时跳过 ShowConfiguration2, 其它切换仍检查返回值与活动身份。

本轮微波实验炉回归中, 99个重建实体最大差集0、229个实例位置一致、674个已登记干涉且新增0、STEP 202实体及原基准通过。日志中回折边7654 s是墙钟耗时, 系统事件确认期间有合盖待机/休眠（约18:34至20:41）, 不能作为同等时长活动CAD计算的证据。

验证用途使用新专用实例, 正常退出、重连/重试与强制清理分别记入 `runtime_events.jsonl`。普通建模仍写 output/, 回归和独立复验写 qa/; qa/archive/ 只读、禁止 resume。装配图使用 `AsmGeo` 是对 `GetPolylines7` 的已记录绕行, 零件图仍可能经过该 API; 超时看守与重画不证明根因已修复, 详见第4节第10条。

## 1. 建模与装配

| # | 行为 | 结论 | 来源 | 内核位置 |
|---|---|---|---|---|
| 1 | 基准面草图坐标映射 | 前视 (X,Y)→(X,Y)；**上视 (X,Z)→(X,−Z)**；**右视 (Z,Y)→(−Z,Y)** | CFC | `Sk.LX/LY` |
| 2 | 偏移基准面方向 | 正距离沿法向；负距离需 `OptionFlip` | CFC | `Sw.Plane` |
| 3 | 切除方向标志 | `FeatureCut4` 的 Flip 与拉伸相反: Flip=false 朝 −法向 | CFC | `Sk.Cut` |
| 4 | **逐段折线不闭合** | 关闭自动关系后端点不合并; `SketchManager.AddToDB = true` 时自动合并且绕过捕捉 | CFC | `Sk` 构造 |
| 5 | **装配变换矩阵约定** | `ArrayData[0..2]` = 局部 X 轴在父坐标中的方向 (**行向量约定**)，不是列向量 | CFC | `Xf.Fill` |
| 6 | 批量插入 | `AddComponents3` 不需要预先打开被引用文档，规避约 34 个文档上限 | CFC | `AsmBuild` |
| 7 | 质量覆盖 | `MassProperty.SetOverrideMassValue` + `OverrideMass=true`，随文件保存 | CFC | `Sw.OverrideMass` |
| 8 | 特征级外观 | `Feature.SetMaterialPropertyValues2`，单实体零件可多色 | CFC | `Sw.PaintFeature` / `Dt.Paint` |
| 9 | 双侧贯穿切除 | 必须"双端"(Sd=false) + 两个方向各自 ThroughAll；Sd=true 配 ThroughAllBoth 静默失败 | CFC | `Sk.CutThru` |
| 10 | 自定义材料库 | 未注册到"文件位置"的 .sldmat 无法加载 → 用库材质 + 质量覆盖 + 属性"材料"写 GB 牌号 | CFC | `Cat` |
| 11 | 零部件 > 500 的装配体 | 自动进入大型装配体模式 (轻化)，SOLIDWORKS CAM 插件弹模态框阻塞 API → 打开时 `OverrideDefaultLoadLightweight`，看门狗只在专用实例中点"确定" | CFC (本平台未回归) | `Sw.Open`、看门狗 |
| 12 | 长时间批量建模 | 专用实例内存持续增长后崩溃 (0x800706BA) → 超过阈值即退出重启 | CFC (运行开始时超限重启: 2026-10-10 回归；完整性检查、出图、参考检查的循环开头超限重启: 2026-10-13 起微波实验炉 5.3~9.8 GB、M03 5.0~8.4 GB 多次触发，重启后运行通过；两张图之间的回收: 本平台未回归) | `Sw.Recycle`、`Sw.Connect` |
| 13 | 局部重建零件后 | 装配体记录的内部 ID 不一致 (IdMismatch) → 按"紧固件组 → 模块 → 总装"顺序只重建顶层再保存 | CFC (未启用，`Integrity.Refresh` 已移除，历史见 git) | — |
| 13a | **装配体再打开报 NeedsRegen** | 建装配体时 `ForceRebuild3(false)` (整体重建) 会在内存中重建被引用零件、刷新其重建戳，而零件文件不存盘 → 再打开即 NeedsRegen (CFC 末次完整性检查 9 条、平台 M03 回归首跑 8 条均为此) → 零件在建模流水线中已重建保存，装配体只重建顶层 `ForceRebuild3(true)` | CFC / 本轮 | `AsmBuild.Build` |
| 14 | `AddComponent5` | 被引用零件须先在内存中打开 | PG | `MateAsm.Create` |
| 15 | **齿轮配合是增量约束** | 只有"新添加配合"会触发完整求解；`SetTransformAndSolve2`、`DragOperator`、修改已有角度配合数值都不能正确驱动齿轮配合，会破坏相位 | PG | `MateAsm`、运动学校核 |
| 16 | 齿轮配合方向 | Flip 与 SolidWorks 内部实体排序有关 → 临时角度配合驱动后核对，自动翻转 | PG | `PlanetaryGearbox.BuildAssemblies` |
| 17 | 冗余齿轮配合 | 6 个配合约束 1 个自由度时拖动误差分摊、相位错乱 → 只保留最小无冗余集合 (N+1 个) | PG | 同上 |
| 18 | 齿轮配合不保留绝对相位历史 | 核对装配状态时按增量或按齿距取模比较。太阳轮转角只能读到模 360° 的值，用重合配合"归零"时求解器可能多转一整圈 (m=1.5、21/27/75 实测：从 −180° 继续转到 −360°，行星架 −78.75° = −360/4.571)；默认 i=5 恰好走了近路，掩盖了这一点 → 运动学校核先确定整圈数 k，再要求行星架与各行星轮在同一个 k 下吻合 | PG / 2026-10-10 | `PlanetaryGearbox.Residual` |
| 19 | 选取圆柱面建基准轴 | 按坐标点选 (`SelectByID2` FACE) 受当前视图方向影响，点恰在圆柱面上时会选到端面或什么都不选 → 按圆柱参数 (轴向、过点、半径) 遍历实体面精确查找 | PG / 本轮 | `Features.AxisFromCylinder` |
| 20 | **`AddMate5` 错误码** | `swAddMateError_NoError` 的值是 **1** 不是 0；一律与枚举比较 | 本轮 | `MateAsm.Mate` |
| 21 | 打开后选择与加配合 | `SelectByID2` / `AddMate5` 作用于活动文档 → 打开装配体后先 `ActivateDoc3` | PG | `Sw.Activate` |
| 22 | 浮动零部件判据 | 固定布局装配全部固定；配合定位的机构件有意保留自由度 → "浮动" = 未固定且 `GetMates()` 为空 | 本轮 | `Integrity.Models` |
| 23 | 批量固定零部件 | 全部选中后 `FixComponent` 偶有漏固定 (微波实验炉箱体模块 2026-10-11：4 个，含 3 个子装配；同一装配体前几次运行正常) → 存盘前逐个读回 `IsFixed()`，未固定的单独再固定，仍失败即报错 | 2026-10-11 | `AsmBuild.EnsureFixed` |
| 24 | **切除的特征范围** | 多实体零件中只切指定实体：草图以 Mark 0 选中，实体以 **Mark 8** 选中 (`Body2.Select2` + `SelectData.Mark`)，`FeatureCut4` 的 UseFeatScope = true、UseAutoSelect = false；Mark 1/2/4 时返回 null。贯穿切除与盲孔切除均实测只改动选中实体 (与之重叠的实体体积不变)。特征之后实体会改名 (如 `切除-拉伸4`)，旧 `Body2` 指针不再可靠 → 每次从新特征的面取所在实体 | 2026-10-13 | `Sk.Cut/CutThru` 的 scope、`Prism.Build` |
| 25 | 临时实体 (Modeler) | `CreateBodyFromBox(double[9])` 可用：前 3 个数 = **底面中心**，再 3 个 = 轴向，然后宽、长、高 (高沿轴向，米)；`CreateBodyFromBox3` 同样传参报 `DISP_E_ARRAYISLOCKED`，`ICreateBodyFromBox/2` 返回 null。截面取样建出薄板后核对其沿轴范围 | 2026-10-13 | `Prism.Section` |
| 26 | COM 调用开销 | 载入大装配 (微波实验炉) 的会话里每次 COM 调用约 10 ms 量级：逐边 9 点取样一个实体就要 10 s → 只在需要时取，优先用顶点 (`Body2.GetVertices`) | 2026-10-13 | `Prism.Recognize` |
| 27 | **钣金基体法兰** | `CreateDefinition(swFmBaseFlange)` + `CreateFeature`：板材**总是从草图面朝其法向的反方向加厚**，三个基准面、正负偏移都一样，`ReverseThickness` 设 true / false 结果相同 → 草图一律画在板的上表面 (沿法向坐标较大的一面) | 2026-10-14 | `Sk.BaseFlange` |
| 28 | **钣金边线法兰** | 每条边先 `InsertSketchForEdgeFlange(边, 90°, reverse)` 建轮廓草图 (转换该边后沿草图 +Y 补成矩形)，再 `EdgeFlangeFeatureData.AddEdges(边, 草图)` + `CreateFeature`。边与草图须以**强类型数组** (`Edge[]` / `Sketch[]`) 传入，传 `object[]` 时 `CreateFeature` 返回 null。法兰朝哪侧就选基板哪侧表面上的边，`reverse` 取 true 时长度从基板另一侧表面量起 (外部虚拟交点；取 false 多出一个板厚)。`GapDistance` 是角部间隙：方头相接的两法兰各自止于对方内表面以内 间隙/√2 处 (原件 0.141 mm ↔ 间隙 0.2) | 2026-10-14 | `SheetMetal.EdgeFlanges` |
| 29 | 钣金零件的特征树 | 末尾总是"平板型式"，之后新建的草图不是最后一个特征 → `Sk.End` 退出前先取当前草图 (`SketchManager.ActiveSketch`) | 2026-10-14 | `Sk.End` |
| 30 | **多实体零件中的边指针** | 建边线法兰轮廓草图、进入草图编辑后，先前取到的 `Edge` 对象失效 (`RPC_E_DISCONNECTED`)；单实体零件里不出现 → 法兰边只记两端点，每次用时从实体上按坐标重新找，草图从其特征 `GetSpecificFeature2` 取 | 2026-10-14 | `SheetMetal.EdgeFlanges` |
| 31 | **多边边线法兰只用第一张轮廓草图** | 一个边线法兰特征同时做多条边时 (`CreateFeature` 与旧 `InsertSheetMetalEdgeFlange2` 都一样)，只有第一张轮廓草图成为法兰的父特征，其余草图留在顶层、无子特征，其余边按整边默认轮廓建出 (压缩这些草图几何不变)。它们删不掉 (`DeleteSelection`、`DeleteSelection2` 各选项、释放 COM 引用后均失败)；只传一张、其余传 null 或共用一张时法兰返回 null；逐边分开建则角部几何不同 (面 42 对 38) → 压缩这些草图并核对体积不变，`Sw.OrphanSketches` 不计已压缩的草图 | 2026-10-14 | `SheetMetal.EdgeFlanges` |
| 32 | **冲孔板 (上千个孔) 的建法** | 封板 4 有 1856 个孔，三种建法实测：孔一开始就画在基体法兰草图里，之后每张法兰轮廓草图退出、每次压缩都连孔整体重建 (四条法兰 249 s、回折边 1284 s，整机运行中回折边约 40 分钟后返回 null)；孔在法兰建完后用一个切除特征切出，建模快，但含此零件的工程图出视图 23 s、**保存 40 分钟以上不返回** (普通零件里同样的切除也要 54 s；导入几何 1 s)；孔补画进基体法兰的草图 (法兰都建完后编辑该草图，只重建一次)，建模 58 s、出视图 4 s、保存 1 s → 用最后一种 | 2026-10-15 | `SheetMetal.Build`、`Sk.Edit` |
| 33 | **钣金零件偶发以展平状态保存** | 整机运行中机架封板 2 保存时平板型式未压缩 (零件展平, 包围盒 Z[-2,0])，装入装配体后与机架新增 16 处干涉；建法与同次运行中正常的封板 1 完全相同，单独按运行步骤重建、再跑整机均未复现 → 原因未查明，作为防线处理：钣金建模每步之后核对本实体的平板型式 (特征树最后一个) 仍压缩，`Cat` 保存前 `Sw.Fold` 把未压缩的平板型式全部压缩并写日志 | 2026-10-16 | `Sw.Fold`、`SheetMetal.Build`、`Cat.Finish` |
| 34 | 特征偶发返回 null | M03 回归 (2026-10-15 10:38，新启动的专用实例) 中零件库 PP 扇形喷嘴的 `拉伸 16` 返回 null，同一代码前后 7 次运行均正常、紧接着重跑即通过 → 第一道防线截住、运行判失败 (没有带着缺特征的零件往下走)；同样的偶发还有 23 条 (`FixComponent`)、33 条 (展平)。遇到单次的特征失败先重跑一次，复现再查参数 | 2026-10-15 | `Sk.Check` |
| 35 | **实体平面草图与 3D 坐标映射** | 在平面 `Face2` 上进入草图 (`Sk.OnFace`, `pl=-1`) 后，通过 `Sketch.ModelToSketchTransform` + `Geom.XfPoint` 将模型 3D 坐标 (m) 投影为局部草图坐标 (`ToSketchMm` / `Circ3D` / `Line3D`)，配合 `CutThru(0)` 贯穿切除；`P2-001` 独立只读复验中心孔 `(0,0)` 与倒角后圆柱段 `Z=0..34 mm` 误差 `< 1e-7 m` | 2026-11-22 (`phase2_showcase`) | `Sk.OnFace` / `ToSketchMm` |
| 36 | **多特征具名参数与单配置方程绑定** | 同零件内可建多个独立命名草图/特征/尺寸的 `Parameters.Block` (`BaseSk`/`BaseBoss` + `StepSk`/`StepBoss`)，经单配置 `Add2` (`SetEquation` / `BindDimension`) 驱动；`EvaluateAll()` 后须按变量名重新查找索引防止自动求解排序移位；`P2-001` 重开读回 6 个具名尺寸与解析体积全一致 (`0.000000 mm³`)。多配置 `Add3` 仍保持禁止 | 2026-11-22 (`phase2_showcase`) | `Parameters.SetEquation` / `BindDimension` |
| 37 | **偏心圆周阵列与偏移基准面镜像** | `FeatureCircularPattern4` 接受 `Features.AxisFromCylinder` 建出的任意偏心 `RefAxis` (`swSelDATUMAXES` Mark 1 + 种子特征 Mark 4)；`InsertMirrorFeature2` 接受 `Sw.Plane` 偏移基准面 (种子 Mark 1 + `swSelDATUMPLANES` Mark 2)；`P2-002` 7 个通孔独立只读复验误差 `< 1e-7 m` | 2026-11-22 (`phase2_showcase`) | `PatternFeatures.Circular` / `Mirror` |
| 38 | **倒角、扫掠、放样与抽壳特征** | `InsertFeatureChamfer` (角度-距离 `swChamferAngleDistance=1`, 边线 Mark 0, `KeepFeature \| TangentPropagation`) 对圆孔口 (`P2-001`) 与底面闭环 4 边 (`P2-005`) 体积误差 `0.000000 mm³`；`InsertProtrusionSwept4` (轮廓草图 Mark 1 + 路径草图 Mark 4, 由 `Sk.FinishSketch` 建草图) 90° 弯管 (`P2-003`) 与 Pappus 质心定理精确一致；`InsertProtrusionBlend2` (多截面草图依次 Mark 1) 矩形变径放样 (`P2-004`) 体积 `70000.000000 mm³` 精确一致；`ModelDoc2.InsertFeatureShell` 无返回值 (开口面 Mark 1)，经 `LastFeature.GetTypeName2() == "Shell"` + `GetErrorCode2` + 体积校验，`P2-005` 抽壳+倒角精确一致 | 2026-11-22 (`phase2_showcase`) | `Features.Chamfer*` / `Sweep` / `Loft` / `Shell` |
| 39 | **中齿数渐开线齿轮齿根过渡 ($z=30\sim41$)** | $\alpha=20^\circ$ 且 $r_f < r_b$ 时，原名义圆角 $0.38m$ 在 $z=30\sim41$ 使切点半径 $t \ge r_b$；改为与齿根圆和基圆渐开线起点双相切的受限圆角 $\rho_{\text{eff}} = \min((r_b^2 - r_f^2)/(2r_f), r_b\tan(0.90\cdot\text{spaceHalf}))$。实测 `P2-006` ($z=36, m=2$) 拉伸与中心孔建模一次通过，体积与 Green 定理精确积分仅差 `4.16 mm³` (0.007%, 来自 12 点 `CreateSpline2` 插值)，原 $z=18/27/72$ 分支逐段不变 | 2026-11-22 (`phase2_showcase`) | `Gears.External` |
| 40 | **`IDimension.GetType()` 返回 `swDimensionParamType_e`** | `IDimension.GetType()` 返回的是 `swDimensionParamType_e`（`DoubleLinear=0`、`DoubleAngular=1`、`Integer=2`），**不是** `swDimensionType_e`（后者供 `IDisplayDimension.Type2` 使用，`swLinearDimension=2`）。按后者判断会把长度尺寸漏换算为米、把角度误当毫米 → 统一按 `swDimensionParamType_e` 换算为 `mm`/`deg`/`count` | 2026-11-29 (`cad inspect`) | `AtomicOps.ConvertDimensionValue` |

## 2. 工程图

| # | 行为 | 结论 | 来源 |
|---|---|---|---|
| 1 | 活动视图中的草图坐标 | 视图局部坐标 (模型尺度，原点 = 模型原点投影) | CFC |
| 2 | `GetPolylines7` 返回坐标 | **以视图中心 `View.Position` 为原点**，模型尺度；图纸坐标 = Position + 比例 × 局部坐标 | CFC |
| 3a | **`GetPolylines7` 记录中的几何长度不可全信** | 由样条转成的折线 (导入件常见) 第二个数为 17，后面却没有几何数据、直接是线属性和点 → 按它跳过会错位，之后全部读乱 (曾使数组长度为负而抛异常，被吞掉后整张装配图漏标外形尺寸)。`Drw.ParsePolylines` 对每条记录两种解释都试，以下一条记录起点是否合理来定；仍读不出时停止并记日志，不抛异常 | 2026-10-10 (微波实验炉) |
| 3 | `GetPolylines7` 中的整圆 | 记录 = [类型, gs, 几何(gs), 线属性 6, 点数, 点]；圆/圆弧类型 1、gs=12；**起点 = 终点即整圆**。按离散点拟合判定不稳 | CFC |
| 4 | 精确选边 | `GetPolylines7` 的实体对象 + `View.SelectEntity`，比屏幕坐标拾取可靠 (剖视图多实体重叠时拾取会选错)。装配图中同一零件有多个实例时例外，见第 26 条 | CFC |
| 5 | `DrawingDoc.AutoDimension` | 对工程图视图恒返回 BadOptionValue → 自行实现尺寸规则 | CFC |
| 6 | `View.InsertHoleTable2` | 只有表头无数据行 → 自行生成孔坐标表 (TableAnnotation) | CFC |
| 7 | `Sheet.SetScale` / `SetProperties2` | 不生效 → `DrawingDoc.SetupSheet5` 并读回校验；插入首个视图会自动改比例，放完视图再设一次 | CFC |
| 8 | GB 模板中的图纸格式路径 | 指向模板作者机器，A0 时 `SetupSheet5` 失败 → 回退到安装目录 `lang\chinese-simplified\sheetformat\` 同名文件 | CFC (A0 出图本平台未回归) |
| 9 | **GB A1 模板** | 新建的工程图导出 PDF 时全部视图丢失 → 装配图只用 A2 或 A0 | CFC |
| 10 | A0 模板文档属性 | 质量单位 g、显示基准轴/原点 → 关闭显示；明细表质量改取零件属性"质量" | CFC (本平台未回归) |
| 11 | 顶层明细表 | `InsertBomTable4` 配置名传 "" 时静默返回 null，须传当前配置名 | CFC (总装顶层明细本平台未回归) |
| 12 | 断裂视图 `InsertBreak2` 位置 | 相对视图中心的图纸坐标 (m)；断开后视图仍以 Position 为中心收缩 | CFC |
| 13 | 断开后再标尺寸 | 新尺寸被映射到图外 → **尺寸须在断开前标注**；孔标记与孔坐标表在断开后作图纸注释插入 | CFC |
| 14 | 自动中心符号线/轴线 | 工程图**文档级**选项，新建时打开即可，不改用户系统选项 | CFC |
| 15 | 视图方向 `Orientation3` | 第 i 行 = 模型第 i 轴在视图中的像；等轴测 = Rx(35.26°)·Ry(−45°) | CFC |
| 16 | 大装配体工程图 PDF | 视图后台生成，新建后立即导出为空白 → 保存后重新打开再导出 | CFC |
| 17 | 大装配体工程图保存 | 偶发 err=1 → 稍候重试；仍失败则存临时名再替换。微波实验炉配电盘装配图 (2026-10-10) 重试与临时名都报 err=1，两个文件却都已写出并被未关闭的文档占用 → 失败时关闭文档、删掉半成品文件，整张图重画一次 | CFC / 2026-10-10 |
| 18 | **侧看的圆边** (回转体侧视图的端面) | `GetPolylines7` 以圆弧记录返回 (type=1, gs=12)，投影中起点 ≠ 终点，折线点共线 (内齿圈侧视图实测 68 点)，几何中的法向在视图平面内；既不是整圆也不是两点直线 → 解析为与坐标轴平行的"软直线"，仅作外形尺寸后备 (对圆边标尺寸取圆心，圆心正在该直线上) | 本轮 (`cad dump`) |
| 19 | 孔的判定 | 板件规则原把视图中所有整圆当孔，盘类零件的外圆、凸台、圆角边会被列进孔坐标表 → 孔 = 相邻凹圆柱/圆锥面的圆边 (`FaceInSurfaceSense()=false`，圆柱曲面法向朝外) | 本轮 |
| 20 | 齿轮剖视图的伪直径 | 剖切面后方的齿侧轮廓投影成对称水平线，会被当成直径标注 → 零件属性 `_DIAS` 指定只标的直径 (`Part.Dias`)，齿轮参数用参数表 (`Part.Table`) 表达 | 本轮 |
| 21 | **剖视图中的重合边** | 同一条轮廓线可能以两条重合的边返回 (剖切面边界与轮廓线各一条)，其中一条选中后标不上尺寸；先遇到哪条取决于返回顺序 (m=1.5 太阳轮轴 Ø12 因此漏标，默认 Ø16 恰好先遇到能标的一条) → 同一直径的每对候选边都试，标注成功才算完成 | 2026-10-10 (`cad dump`) |
| 22 | 装配图比例随运行变化 | 自动序号的位置每次相差几毫米，偶尔还读回远在图纸之外的位置 (视图组连同注释读成 161×4706 mm)。行星齿轮装配图 1:1.5 实测 331 mm 对可用 326 mm，6 次运行中 2 次被判放不下而改用 1:2 (回归基准当场抓到) → 任何图幅之外 0.5 m 以上的读数视为无效并记日志；允许超出不多于一个注释外扩量 (6 mm)，是否真正出框由 PDF 版面审核判定；每次记录实测外框。微波实验炉箱体模块装配图 10 次运行中 9 次 1:10 量得 192×306 mm，1 次 (2026-10-15) 量得 192×406 mm 超出可用区 326 mm、改用 1:15。当时的日志已清理；探针实测到的同类现象是自动序号的存储位置偶尔与它的序号圆不一致 (第 25 条)：读数是真实的存储位置，保存后的图纸就画在那里，并非读错 → 自动序号后先把这类序号移回序号圆 (`FixBalloons`)，版面校核对序号再并上序号圆 (只会更严)；允差与 0.5 m 判据不变。若比例仍偶发变化而日志无移回记录，说明另有原因 | 2026-10-10 / 2026-10-17 |
| 23 | 投影视图被移到父视图另一侧 | m=1.5 内齿圈 4 次运行中 2 次：侧视图建好时在主视图右侧 (x=0.250)，之后的重建把它移到左侧 (x=0.031，以主视图 x=0.141 为轴镜像)，压住图框，版面审核报出框；内齿圈两侧投影相同，看不出是哪一侧 → 建视图后与存盘前各核对一次实际位置 (投影视图只核对可移动的方向)，偏离 20 mm 以上即改回并记日志 | 2026-10-10 |
| 24 | **自动序号与顶层明细表** | `AutoBalloon5` 在插入明细表之前执行，序号挂在叶零件上，`IgnoreMultiple` 只忽略同一零件的其余实例；之后插入"仅顶层"明细表 (子装配占一行)，同一子装配里不同零件上的序号都显示该子装配的项号 —— 微波实验炉总装图 4 项 8 个序号 (项 1 四个、项 2 三个，2026-10-10 起每次如此)。序号所指零部件可读：`Annotation.GetAttachedEntities3` 的边 → `Entity.GetComponent` 为叶零部件，沿 `GetParent` 上溯到顶层 → 按明细表项 (顶层明细取顶层零部件，否则取零件；文件 + 配置) 每项只留自动序号返回顺序中的第一个，其余删除；明细表插入后再按序号显示的项号复核一次 (`Note.GetText`)。总装图 8 → 3 个 (项 1、2、4；项 3 配电盘模块在主视图中被遮挡，无可挂的边) | 2026-10-16 (`cad probe-asm`) |
| 25 | **自动序号的存储位置与序号圆不一致** | 自动序号偶尔 `Annotation.GetPosition` (存储位置，`Note.GetExtent` 的引线范围与之一致) 与 `Note.GetBalloonInfo` 的序号圆 (自动布局排定的空位) 相距很远，重建不改变两者；保存后重新打开 (导出 PDF 即如此) 按存储位置画。微波实验炉总装图删除重复序号 (第 24 条) 后 8 次中 4 次出现，每次都是同一两个序号：一个存到视图上方 146 mm 外 (引线斜穿主视图)，一个与另一序号叠在同一处 —— 存储位置正是被删掉的同项序号原来的空位，序号圆则在它自己的空位上；不删除时 (8 个序号) 未见。箱体模块装配图 2026-10-15 那次 1:15 量得 192×406 mm 属同类现象 (读数真实、但有一个注释存到了 100 mm 外)，本轮未能在该图上复现 → `FixBalloons` 把存储位置设到序号圆心，重建后按新圆心与目标之差再修一次，读回核对；仍不一致记日志，版面校核对序号按存储位置与序号圆的并集计。修回后保存、重新打开导出的 PDF 中序号在布局位置 (已看图) | 2026-10-16 / 2026-10-17 (`cad probe-asm`) |
| 26 | **装配图中按实体选边会选到别的实例** | 微波实验炉配电盘模块装配图 (2026-10-16 16:59 运行，1:4) 主视图竖直外形尺寸量成 220 (应为面板总高 480)：PDF 上尺寸界线一端在中间横线槽下沿 (y=−20)，一端在镜像放置的右侧竖线槽下端 (y=−240)。`cad dump` 探针：记录解析无错位 (10142 条记录与实体一一对应，与电源模块的折线记录无关)；外轮廓 y=±240 处有 9 条重合的水平线 (面板边的分段、三根同型横线槽的长边、两根竖线槽的端头)，原逻辑按 y 排序取第一条，取哪条由 1e-12 级舍入决定 (这次取到竖线槽端头)。装配体视图 `GetPolylines7` 给出的边**不带零部件** (`Entity.GetComponent()` 为 null，几何在零件坐标系，同一零件各实例共用)，`View.SelectEntity` 收到后自行挑一个实例，同一张图每次打开、每次出图挑的都可能不同：同一对边先后量成 220 / 440 / 180 / 260 / 40，也有全部碰巧挑对的时候；只有单实例零件 (面板) 的边总是对的。基准运行 (2026-10-16 11:31) 量出 480 是碰巧挑对了实例。另：`View.GetVisibleComponents` 在新建的视图与重新打开的图纸中都返回空；`Component2.GetCorrespondingEntity` 返回的实例边 `GetComponent()` 也是 null，选中后 `GetSelectedObjectsComponent4` 读不出实例，但用它标注，尺寸落在正确的实例上 → 外形尺寸 (`Drw.ExtentDim`) 在极值 0.001 mm 内的边中长边优先；按记录位置定实例 (`Drw.InstanceEnt`：视图所示装配体的全部零件实例 `Transform2` + 视图 `ModelToViewTransform`，把边的两端投到图纸上，记录两点落在投影线段 0.01 mm 内的即是) 后取对应边再标注；标注后读回 `Dimension.SystemValue` 与几何距离核对，不符即删除，改用原实体或换下一对边，都不符则不标并记日志 (不留量错的尺寸)。(2026-10-26 起装配图视图的几何改取各零部件的可见边 (`Drw.AsmGeo`，见第 4 节第 10 条)，边本身带零部件，选中即是该实例，按实例换边 (`InstanceEnt`) 只留给调试命令。2026-10-20 起出图中不再读回：按实例选边、第一个标注成功的即采用，没能换成实例上的边时记日志；是否量对由后处理从 PDF 读出图上实际印出的标注值与几何值核对，不符则校核"外形尺寸读数与几何一致"不通过 —— 不再当场换边重标。)验证：只有读回核对时 (实例还没定对) `cad probe-asm` 出图 9 次，每次删掉 1~4 个量错的竖直尺寸后都落到 480；按实例选边后出图 7 次 (两次运行各自的模型)，900 / 480 / 174.1 全部一次量对、无重选；`cad dump` 探针中 8 对候选边按实例选边全部量对，定出的实例与几何一致 (最下边在下线槽，最上边在上线槽，竖线槽端头分属左右两根)。回归基准原先只比尺寸个数，抓不到量错的数值 → 图纸目录另记外形尺寸读数 (`index.json` 的 `extents`；2026-10-20 起为后处理从 PDF 读出的标注值)，回归基准逐个比对 (±0.05 mm) | 2026-10-17 (`cad dump`、`cad probe-asm`) / 2026-10-18 |
| 27 | 装配图视图偶发漏画零部件 | 同一张配电盘模块装配图，基准运行 (2026-10-16 11:31) 主视图与轴测图中电源模块底座 (S8VK_C24024_BASE，在两层子装配 A12/A13 内) 没有画出 (视图边数 9967 / 15476，正常 10142 / 15646；视图显示的零部件 47 个，正常 48 个)，俯视图中却有 (深度 174.10 正是量到它)。该零部件在三个视图中均为可见 (`DrawingComponent.Visible`，视图未隐藏零部件，视图非轻化)，重新打开图纸仍缺。用该次运行自己的模型再出图 3 次、用 16:59 运行的模型出图 13 次，全部画出 → 偶发，原因未查明。回归基准 (比例、尺寸数、序号数) 抓不到 (外形尺寸读数也只在漏画的零部件处于外轮廓时才会变)；`cad dump` 列出各视图显示的零部件数，可与正常运行对照 | 2026-10-17 (`cad dump`、`cad probe-asm`) |
| 28 | **导入件的短样条边看似直线** | `GetPolylines7` 中只有两个折线点的记录不一定是直线边：导入件 (STEP) 的短样条边也只给两点，坐标上与水平 / 竖直线无异。微波实验炉磁控管电源模块装配图主视图最高处是顶部螺钉头样条边的小段 (图上 0.07~0.39 mm)，外形尺寸按它与箱体下沿算应为 215.95，选中它标注时 SolidWorks 却量成 208.37 (箱体上下沿)，自 2026-10-10 首次出图即如此，到 PDF 读数核对 (第 26 条) 才发现 → `Drw.ExtentDim` 从极值往里逐条核对曲线类型，外形取可用边之间 (只查到第一条可用边为止)：可用 = 直线或圆 (`Curve.IsLine() \|\| IsCircle()`)，轮廓线 `SilhouetteEdge` 照旧可用，样条等不用。圆必须保留：回转体侧视图的外形边是侧看的圆 (量到圆心，圆心正在该直线上)，第一版只认直线时行星齿轮内齿圈、行星架、装配图的侧视外形尺寸全部消失，回归基准当场报出。改后该尺寸为 214.67 (螺钉头座的平顶到箱体下沿)，与几何一致 | 2026-10-20 (PDF 矢量分析) |
| 29 | **回转体剖视图 `A-A` 标题与剖切线出框** | SolidWorks 在剖视图上方自动放置 `A-A` 视图标题 (高约 22 mm)，`PartDrawingEngine` 原顶距 `MT=12 mm` 在 `P2-006` (Ø76 齿轮 2:1) 时使 `A-A` 出框；同时原剖切线半长 `0.8 × 直径` 在放大比例下伸出纸顶 15 mm → 回转体视图顶距预留 `30 mm`，剖切线改为按图纸尺度两端各伸出 `8 mm` (`r + 0.008 / s1`)。实测 `PG-001/002` 与 `CFC650-GY-*` 原有比例全部不变，`P2-006` (1:1) 版面 0 问题通过 | 2026-11-22 (`phase2_showcase`) |
| 30 | **视图偏离改回时附着尺寸被拖出图框** | 触发第 23 条视图跳位 (`P2-003` 侧视图在最终 `ForceRebuild3` 时从 `x=0.313` 跳至 `0.019`) 后，`Place` 将视图拉回原位时 SolidWorks 会把附着的孔径标注按改回位移连带拖出右图框 (`x=565 mm`) → `Place` 传入图幅尺寸，拉回视图后对因此越界且还原后仍在框内的 `swDisplayDimension` 反向回调 `(-dx, -dy)`；并由 `DrawingSpec.MainNormal` 允许显式指定主视图法向 (避免弯管等零件被 `HoleFace` 误选端面为主视图) | 2026-11-22 (`phase2_showcase`) |

2026-11-01 标准视图名标定：本机 31.5.0 对已确认旧 RS-001 与新 RS-001 的 `GetModelViewNames()` 均实际返回 `*Front`、`*Back`、`*Left`、`*Right`、`*Top`、`*Bottom`、`*Isometric` 等英文名称；传入硬编码 `*前视` 时主视图创建返回 null，六案例首次运行及原样续跑均出图 0/7。注册表语言开关为 0 不能代替实例实际读回，也不足以认定 UI 语言已改变。`Drw.StandardViewName` 优先保留模型已有中文名，否则仅选择实际存在的对应英文标准名，两种都缺失时失败；不修改模型方向、图纸规则或基准允差。诊断与两次失败清单保留在 `qa/_cad06_closeout_20261101/`，临时探针已移除，探针专用实例正常退出、强制清理 0。修正后的六案例 `qa/20261101_173600_reg_reasw_parametric_patterns` 从 drawings 续跑通过原样基准，7 张图及 19 个 PDF 外形读数一致；构建 0 警告/0 错误，纯逻辑 198/198，本次未重跑其他项目。

工程图版面规则 (视图选择、比例、尺寸、孔坐标表、断开画法、明细表、技术要求) 见内核 `Drawings.cs` / `PartDrawingEngine.cs` / `AsmDrawingEngine.cs` / `DrawingGeometry.cs` / `DrawingIndex.cs`；版面由 `python/audit_drawings.py` 自检 (超出图框 / 压标题栏 / 文字重叠 / 图线压技术要求)。

## 3. 导出与交付

| # | 行为 | 结论 | 来源 |
|---|---|---|---|
| 1 | STEP 颜色 | 须 AP214 (AP203 不含颜色) + "输出面/边属性" + "输出外观"；三项为用户级选项，导出时临时设置、导出后恢复 | CFC |
| 2 | 隐藏零部件 | 不写入 STEP → 导出前显示 | CFC |
| 3 | **STEP 导出了别的文档** | 旧平台多文档会话中，晚绑定调用 `IModelDocExtension.SaveAs` 时 `ExportData` 以 VT_EMPTY 封送 → `DISP_E_TYPEMISMATCH`，随后回退到另一保存方法导出了当前活动文档；格式合法、字节稳定，几何却不是本次模型。内核用早期绑定直接调用，并在导出后由 `StepCheck` 核对根产品名与全部零件名 | 旧平台 |
| 4 | STEP 中的中文名 | 以 `\X2\<UTF-16 十六进制>\X0\` 转义；产品名 = 文件名去扩展名。**导入时 SolidWorks 2023 不解码**，把反斜杠换成下划线写进文档名 (`_X2_4e0d…_X0_` = 不锈钢)，配置名的尖括号也变成下划线 (`_默认_按加工_`) → `ImportNames.Clean` 还原 | 本轮 / 2026-10-10 |
| 5 | 激光下料 DXF | 选法向一致的最大平面，`ExportToDWG2` 导出选中面 1:1 | CFC |
| 6 | **STEP 导入** | `GetImportFileData` + `LoadFile4`：微波实验炉 102 MB AP203 (SolidWorks 2024 导出) 导入 138~177 s，229 个零件实例全部还原，体积、包围盒与 STEP 文本解析一致。导入前须临时关闭两个用户级选项：3D Interconnect (开着时导入件是锁定的引用，不能编辑) 与自动导入诊断 (会弹模态框阻塞 API) → `Sw.WithImportPrefs`，原值先记入 `.cad/`，中途退出下次连接自动恢复 | 2026-10-10 |
| 7 | 导入装配的实例位置 | `Component2.GetTotalTransform(false)` = 相对根装配的变换；子件相对父装配的变换 = 子件总变换 × 父件总变换的逆 (`Xf.Relative`)。重建后由设计项目逐件核对 | 2026-10-10 |
| 8 | **FeatureWorks API 不可用** | 授权为 Premium (含 FeatureWorks)，`LoadAddIn` 与 `GetAddInObject("FeatureWorks.FeatureWorksApp")` 成功，但 `RecognizeFeatureAutomatic` 对 5 个零件 (含最简单的直管、纯平面匣钵；单独打开、选中实体与否、标准/钣金选项) 一律返回 0，`CreateFeatures` 返回 false，特征树不变 → 不依赖它，导入件的特征重建由平台自行识别 (`TubeFit` 等) | 2026-10-10 |
| 9 | 零件导出 Parasolid | 内存中的导入零件 `SaveAs(*.x_t, Silent \| Copy)` 可直接导出精确 B-rep；再用 `LoadFile4` 载入为零件 (`Sw.LoadGeometry`)，体积与原件一致 | 2026-10-10 |
| 10 | **面的环不能按共边走向直接取** | 端面 `Loop2.GetCoEdges` 逐段取边，按 `CoEdge.GetSense` 调换 `Edge.GetCurveParams3` 的起止点后，相邻段仍常常首尾不接 (微波炉机架 35 个实体截面面积因此算错) → 识别时按端点首尾相接重排、统一走向 (`Prism.Chain`)，接不上即不认 | 2026-10-11 |
| 11 | 实体顺序 | 同一 x_t 两次载入，`GetBodies2` 返回的实体顺序不同 → 重建实体与原实体一律按体积 + 包围盒对应，不按序号 | 2026-10-11 |
| 12 | `Surface.Evaluate(u, v, 1, 1)` | 返回 15 个数：点、三个导数向量、单位法向 (样条面实测)；参数范围取 `Face2.GetUVBounds` | 2026-10-11 |
| 13 | **实体布尔比对** | `Body2.Copy` + `Operations2(SWBODYCUT)` 求两实体之差：完全相同返回 `EmptyBody` (6)，不相交返回 `DisjointBodies` (5)。机架 41 个截面拉伸实体与原实体互相求差均为空；但含样条面的折边钣金实体与**它自己的原几何**求差、求交都返回 `BooleanFail` (1058) → 逐实体差集只用于重建的实体，保留原几何的实体核对体积、包围盒、面数 (`Prism.Compare`) | 2026-10-11 |
| 14 | **实体体积有数值误差** | `Body2.GetMassProperties` 的体积是数值积分：微波炉炉腔框架 4 根一端斜口的方管，重建件与原几何双向差集均为 0 (形状相同)，体积却是 252565.9 / 252562.9 mm³ (相差 1.2e-5)；另 2 根 ±0.5 mm³；带 9 个孔的钣金托盘相差 1.1e-4 (2026-10-14) → 重建实体与原实体配对时体积只作 ±1e-3 的预筛 (包围盒 ±0.01 mm)，相同与否由差集判定 (≤ 原体积 × 1e-6)；同一份原几何读出的体积 (删去原实体时的配对) 仍按 ±1e-6 | 2026-10-13 |

## 4. 环境与运行时

| # | 行为 | 结论 | 来源 |
|---|---|---|---|
| 1 | 专用实例 | 程序自行启动 SLDWORKS.exe，经 ROT 名称 `SolidWorks_PID_<pid>` 精确连接，绝不附着用户自己的窗口。`.cad/sw_pid.txt` 记 **PID + 进程启动时间**：PID 会被系统复用，只记 PID 时可能把用户后来打开的 SolidWorks 当成专用实例，进而退出或结束它 → 两项都一致才使用，退出 / 结束前再核对一次；旧格式记录一律不认。ROT 名称按整数比较 (旧代码用子串匹配，PID 123 会匹配到 `SolidWorks_PID_1234`) | CFC / 2026-10-10 |
| 2 | "输入尺寸值"用户选项 | 程序标注尺寸时会弹修改框 → 运行期间关闭，原值记在 `.cad/sw_pref_orig.txt`，结束时恢复并**删除记录** (否则用户之后自己改的值每次都会被改回旧值)；异常退出未恢复时下次沿用旧记录 | CFC / 2026-10-10 |
| 3 | 用户窗口占用文件 | 文件被占用无法覆盖 → 每次运行写新目录，从根上避免 | 本轮 |
| 4 | **文件过滤层包装 SLDPRT** | 本机曾有 8 个 SLDPRT 被加上 4096 字节外来文件头 (`88 7d 1c ?? 4f 00 08 00`, 正文不可读)，同一文件不同进程看到的长度不同；时间与 `LdMFilter` 运行吻合 (推断为透明加密类驱动, 未证实)。对外交付 CAD 文件前，先在无该软件的机器上确认能打开 | 旧平台 |
| 5 | .NET 10 + SolidWorks PIA | 早期绑定可用；**不能嵌入互操作类型** (.NET 不支持跨程序集 COM 类型等价)，内核、零件库、设计项目共用同一份 PIA | 本轮 |
| 6 | 静态类 `Run` | 类内若有名为 `Run` 的成员会遮蔽 `CadKernel.Run` → 内核中避免把方法命名为 Run | 本轮 |
| 7 | Python 解释器 | `%LOCALAPPDATA%\Microsoft\WindowsApps\python.exe` (应用执行别名) 可能排在 PATH 前面，在某些进程环境中直接以退出码 49 / 9009 返回、无任何输出 → `config/cad.json` 的 `python` 写解释器完整路径 | 2026-10-10 |
| 8 | 启动专用实例的句柄继承 | `Process.Start(exe)` 在 .NET 中默认 `UseShellExecute=false`，子进程继承调用方的标准输出句柄；SolidWorks 比 `cad` 活得久，一直占着调用方重定向输出的管道，以管道读输出的调用方 (PowerShell `*>`、自动化工具) 永远等不到结束 → 用 `UseShellExecute=true` 启动 | 2026-10-10 |
| 9 | **SolidWorks 占住目录** | 载入或另存文件后，SolidWorks 把该文件所在目录设为进程当前目录，这个目录随后不能删除或改名 ("另一进程正在使用"，重试无效，SolidWorks 空闲时也一样) → 删、换目录之前 `Sw.ReleaseDir` (`SetCurrentWorkingDirectory` 到系统临时目录)，`Sw.Disconnect` 时也释放；改后同一目录随即可删。但不只是当前目录：2026-10-16 实测载入过 x_t 的暂存目录在 `ReleaseDir` 之后仍删不掉，结束专用实例后立即可删 (SolidWorks 对该目录另持有句柄) → 导入在删暂存目录、替换 `geometry/` 之前先退出专用实例 (`Sw.Shutdown`)；旧版曾在整目录改名失败时退为逐文件替换, 该方案会在中途失败时丢失原数据, 现已移除; 现行导入先校验暂存数据, 再将 geometry/ 与 import.json 成对提交, 失败回滚, 回滚不完整则保留备份并报告位置 | 2026-10-11 / 2026-10-16 |
| 10 | **出图时 `GetPolylines7` 偶发挂起** | 平台放在 git worktree (`…\.claude\worktrees\<名>\AI_Mechanical_Engineering_Agent_Platform`，比主目录深 41 个字符) 运行微波实验炉，箱体模块装配图在主视图 `View.GetPolylines7` 处不返回：SolidWorks 空闲、CPU 为 0，对其它 COM 客户端照常响应，界面上该视图未画出，向窗口发 Esc / 重绘无效 (`dotnet-stack` 取栈确认停在 `Drw.Geo`)。4 次运行 4 次如此，其中 1 次是改动前的代码；同一份代码与模型经 `subst W: <平台目录>` 映射到短路径后一次通过。差别只在路径长度：箱体模块里的 A14 热电偶子装配完整路径 232 个字符，按 GBK 计 263 字节，超过 MAX_PATH 260 (主目录下 222 字节) → 推断 SolidWorks 视图生成的某处按 ANSI 路径处理 (未证实)。平台根目录要浅；必须在深目录运行时用 `subst` 映射短盘符，续跑须用同一盘符 (运行目录记录的是绝对路径)。**前置检查** (`PathLimit`，不连接 SolidWorks)：`cad doctor` 按各输入任务、`cad run` / `resume` 按本次运行估算 models/ 下最长的模型路径 (导入设计取 import.json 中的名称，与建模同一套命名；代码中命名的设计取该任务上次运行的 models/；续跑另算运行目录里已有的)，按系统 ANSI 代码页 (`GetACP`，本机 936 = GBK) 计字节：≥ 260 (超出 MAX_PATH，即实测挂起的情形) 时要出图的运行不启动 (退出码 2)、doctor 报 ✗；222 < 字节 < 260 (超过实测可用的最长值、未经运行验证) 提示后照常运行；都给出 subst 建议与映射后的长度。只算模型文件，工程图、导出文件与 SolidWorks 自建的临时文件不在内。**路径不是唯一原因：** 2026-10-19/20 在主目录 (最长模型路径 169 字节) 同样频繁挂起，症状相同 (主目录 M03 回归出图 7 次运行中 5 次挂起，零件图 1 次、其余在装配图主/俯视图取几何时；行星齿轮装配图 1 次)。曾以为是新加的"标注后读回 `Dimension.SystemValue`"所致 (读回前的代码 29ff828 两次通过、关掉读回一次通过)，但 `cad probe-asm` 在同一会话里反复出行星齿轮装配图：现行代码第 6 次挂起，关掉按实例选边第 12 次挂起，**只含序号修复的 9ee9182 第 1 次就挂起** —— 挂起之前执行的代码与改动前相同 → 与读回、实例选边无关，那几次通过属偶然；同期专用实例多次启动即崩溃于 `ucrtbase.dll` (0xc0000409，该文件 2026-10-14 随 Windows 安全更新替换，10-17 首次重启)，原因未查明。**对策**：`Sw.Guard` 给 `GetPolylines7` 设 300 s 超时 (正常最大视图几秒)，超时即结束专用实例 (阻塞的调用随之以 RPC 错误返回)，出图循环重启实例后整张重画 (每张至多 2 次，日志记 "!! … 未返回")；挂起时只结束、不点任何窗口。**2026-10-20/21 续查**：微波实验炉箱体模块装配图 (156 个零部件, 1:10) 主视图取几何在新启动的实例里几乎每次挂起 (整机运行与 `probe-asm` 连续 6 次)，看门狗重画 2 次也画不出；合并前的代码 29ff828 (10-16 用它五次整机都画出了这张图) 现在同样停在 `Drw.Geo` → 与代码无关。逐项排除：只开笔记本屏 / 窗口在外接屏或挪到主屏、关闭 SOLIDWORKS CAM 插件、不遍历零部件，均照样挂起；远程控制软件 (向日葵、GameViewer) 无会话。SolidWorks 日志 (`swxJRNL.swj`) 中挂起前有数百次 `SelectByRay` (选边时 SolidWorks 自行逐实例试探)。原因未查明，候选：10-17 起的系统 / SolidWorks 状态 (此后多次启动即崩溃于 ucrtbase)。**2026-10-22/26 续查与对策**：重启、更新 NVIDIA 驱动 (32.0.16.1742)、修复 SolidWorks、软件 OpenGL、关"高分辨率显示器增强选择"、用 10-16 旧模型、取几何前激活视图、不标尺寸、`GetPolylines7` 选项 0，均照样挂起；本机装有企业透明加密 / DLP (天锐 `LdMFilter.sys` 文件过滤驱动，签名 Xiamen Tipray，向所有进程注入 `LDHOOK64.dll`，策略由服务器下发)，最可疑但无法卸载、IT 不能调整。分离测试：同一视图上只取几何的 `GetPolylines5` 瞬间返回、按零部件取可见边 `GetVisibleEntities2(零部件, Edge)` 正常 (163 个零部件 2~3 s)，按零部件取轮廓线 (`SilhouetteEdge`) 挂起 → 挂起在 `GetPolylines7` 为每条记录解析实体对象时 (swxJRNL 中是 SolidWorks 自己的逐实例 `SelectByRay`)。对策：装配图视图的外形尺寸改用 `Drw.AsmGeo` 取几何 (各零部件可见边经零部件变换与视图变换投到图面，每条边一次 `Edge.GetCurveParams2`，与 `GetPolylines5` 的范围核对一致)，不再调用 `GetPolylines7`；零件图仍用 `GetPolylines7` (孔、回转体尺寸依赖它，挂起少见)，保留超时看守与重画。查证手段：`dotnet-stack report -p <cad 进程>` 看停在哪个调用；挂起时 SolidWorks 仍响应其它 COM 客户端，可经 ROT 名称 `SolidWorks_PID_<pid>` 晚绑定只读查看图纸各视图的尺寸数 | 2026-10-17 / 2026-10-20 |
| 11 | **无 MAC 虚拟网卡 (Wintun / TUN) 触发启动 ~150 MB/s 内存泄漏** | SolidWorks 2023 启动后即使不打开任何文档，后台线程 (`SLDMFCU.dll`) 查询 WMI `Win32_NetworkAdapterConfiguration WHERE IPEnabled=TRUE` 读取 `Description` 与 `MACAddress` 时，遇到无 MAC 地址的三层 `wintun` 虚拟网卡 (本机实测 `Tailscale Tunnel` 与 `FlClash` 的 `Meta Tunnel`，`IF_TYPE=53`、`Status=Up`、`MACAddress=NULL`) 会在 `fastprox.dll` 中单核 100% 死循环，私有内存以 ~150 MB/s 持续暴涨 (5 分钟达 45 GB 并触发 `dwm.exe` 崩溃，与是否开启图形硬件加速或隐藏桌面无关；实测栈内存直接捕获 `Description` / `MACAddress` / `Tailscale Tunnel`)。对策：运行前断开 Tailscale 并关闭代理 TUN 模式（改用系统代理，不建 `wintun` 网卡）；`Env.ActiveMaclessIpAdapters()` 在 `cad doctor` 与 `Sw.Connect()` 启动新实例前主动预警 | 2026-11-18 (线程栈与 WMI 实测) |

## 5. 防假成功的三道防线 (CFC)

SolidWorks 特征 API 在参数不合法时**不抛异常，只返回 null 或什么都不做**。内核在程序层面设三道防线，任何一道不过立即中止并报出零件号：

1. **每个特征后体积校验** (`Sk.Check`)：拉伸必须增加体积，切除必须减少体积。切除方向反、草图没闭合、特征完全落在已有实体内都会被抓住。
2. **孤立草图检查**：草图没有子特征 (未被消费) 即报错。
3. **实体数检查**：零件实体数必须等于设计值 (多材质件可为 2)。

装配级第四道：每个螺栓真实穿过被连接件的孔，螺纹孔按公称直径建模，**干涉检查兼作孔位校核** —— 漏孔、孔位错、孔径小、螺栓顶穿孔底都会报干涉。CFC 首轮检出 1030 处，修正后为 0。
