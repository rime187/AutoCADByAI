using System;
using System.Collections.Generic;
using System.Linq;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

namespace CadKernel
{
    /// <summary>
    /// 内核共享的纯几何数学与 B-Rep 基础辅助。
    /// 统一单位转换、向量/线段几何、实体读取及圆柱面凹凸判定 (与 Verification / Drawings / Prism / SheetMetal 共用同一口径)。
    /// </summary>
    public static class Geom
    {
        public static double Mm(double m) { return m / Sw.MM; }

        public static double[] Mm(double[] m) { return new[] { m[0] / Sw.MM, m[1] / Sw.MM, m[2] / Sw.MM }; }

        public static double[] R6(params double[] v) { return v.Select(x => Math.Round(x, 6) + 0.0).ToArray(); }

        public static double Dot(double[] a, double[] b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }

        public static double[] Sub(double[] a, double[] b) { return new[] { a[0] - b[0], a[1] - b[1], a[2] - b[2] }; }

        public static double Dist2(double[] a, double[] b)
        {
            double dx = a[0] - b[0], dy = a[1] - b[1];
            return Math.Sqrt(dx * dx + dy * dy);
        }

        /// <summary>点 p (m) 经 MathTransform.ArrayData 变换: 行向量, [0..8] 旋转, [9..11] 平移, [12] 比例</summary>
        public static double[] XfPoint(double[] t, double[] p)
        {
            double s = t[12];
            return new[]
            {
                s * (p[0] * t[0] + p[1] * t[3] + p[2] * t[6]) + t[9],
                s * (p[0] * t[1] + p[1] * t[4] + p[2] * t[7]) + t[10],
                s * (p[0] * t[2] + p[1] * t[5] + p[2] * t[8]) + t[11],
            };
        }

        /// <summary>点 (px, py) 到线段 (ax, ay)-(bx, by) 的距离</summary>
        public static double SegDist(double px, double py, double ax, double ay, double bx, double by)
        {
            double dx = bx - ax, dy = by - ay, l2 = dx * dx + dy * dy;
            double t = l2 < 1e-18 ? 0 : Math.Max(0, Math.Min(1, ((px - ax) * dx + (py - ay) * dy) / l2));
            double ex = ax + t * dx - px, ey = ay + t * dy - py;
            return Math.Sqrt(ex * ex + ey * ey);
        }

        /// <summary>面上一点 p 的外法向 n 是否指向轴线 (轴线过 cp[0..2], 方向 cp[3..5])</summary>
        public static bool Concave(double[] p, double[] n, double[] cp)
        {
            double[] v = { p[0] - cp[0], p[1] - cp[1], p[2] - cp[2] };
            double ax = v[0] * cp[3] + v[1] * cp[4] + v[2] * cp[5];
            double[] radial = { v[0] - ax * cp[3], v[1] - ax * cp[4], v[2] - ax * cp[5] };
            return n[0] * radial[0] + n[1] * radial[1] + n[2] * radial[2] < 0;
        }

        /// <summary>
        /// 圆柱面径向法向朝向 (基于 Surface.Evaluate 15 数 + FaceInSurfaceSense 标定算法):
        /// 返回正值表示外圆柱面 (凸台/外圆), 负值表示凹圆柱面 (孔壁); 参数无效返回 NaN。
        /// </summary>
        internal static double CylinderOrientation(double[] cylinder, double[] sample, bool faceInSurfaceSense)
        {
            if (cylinder == null || cylinder.Length != 7 || cylinder.Any(x => !double.IsFinite(x)) || cylinder[6] <= 0) return double.NaN;
            if (sample == null || sample.Length != 15 || sample.Any(x => !double.IsFinite(x))) return double.NaN;
            double axisLength = Math.Sqrt(cylinder[3] * cylinder[3] + cylinder[4] * cylinder[4] + cylinder[5] * cylinder[5]);
            if (axisLength == 0) return double.NaN;
            double ax = cylinder[3] / axisLength, ay = cylinder[4] / axisLength, az = cylinder[5] / axisLength;
            double rx = sample[0] - cylinder[0], ry = sample[1] - cylinder[1], rz = sample[2] - cylinder[2];
            double projection = rx * ax + ry * ay + rz * az;
            double radialDot = (rx - projection * ax) * sample[12] + (ry - projection * ay) * sample[13] + (rz - projection * az) * sample[14];
            return radialDot * (faceInSurfaceSense ? -1 : 1);
        }

        /// <summary>
        /// 精确判定圆柱面是否为凹孔壁 (复用 Verification 与 Drawings 的统一口径)。
        /// 返回 false 时 error 说明原因 (调用方可决定 fail-closed 报错或回退)。
        /// </summary>
        internal static bool TryIsConcaveCylinder(Face2 face, Surface surface, out bool isConcave, out double[] cylinder, out string error)
        {
            isConcave = false; error = null;
            cylinder = surface.CylinderParams as double[];
            var uv = face.GetUVBounds() as double[];
            if (cylinder == null || cylinder.Length != 7 || cylinder.Any(x => !double.IsFinite(x)) || cylinder[6] <= 0
                || uv == null || uv.Length != 4 || uv.Any(x => !double.IsFinite(x)))
            {
                error = "圆柱面参数无效";
                return false;
            }
            var sample = surface.Evaluate((uv[0] + uv[1]) / 2, (uv[2] + uv[3]) / 2, 1, 1) as double[];
            if (sample == null || sample.Length != 15 || sample.Any(x => !double.IsFinite(x)))
            {
                error = "无法读取圆柱面点/法向";
                return false;
            }
            double axisLength = Math.Sqrt(cylinder[3] * cylinder[3] + cylinder[4] * cylinder[4] + cylinder[5] * cylinder[5]);
            if (axisLength == 0)
            {
                error = "圆柱轴向为零";
                return false;
            }
            double orientation = CylinderOrientation(cylinder, sample, face.FaceInSurfaceSense());
            if (!double.IsFinite(orientation) || Math.Abs(orientation) < 1e-12)
            {
                error = "圆柱面朝向不明确";
                return false;
            }
            isConcave = orientation < 0;
            return true;
        }

        public static List<Body2> Solids(ModelDoc2 m, bool visibleOnly = true)
        {
            return ((object[])((PartDoc)m).GetBodies2((int)swBodyType_e.swSolidBody, visibleOnly) ?? new object[0]).Cast<Body2>().ToList();
        }

        /// <summary>特征所在的实体 (特征后实体会改名、旧指针失效, 每次从新特征的面取)</summary>
        public static Body2 BodyOf(Feature f)
        {
            var faces = f.GetFaces() as object[];
            var b = faces == null || faces.Length == 0 ? null : ((Face2)faces[0]).GetBody() as Body2;
            if (b == null) throw new Exception("找不到特征 " + f.Name + " 所在的实体");
            return b;
        }

        public static double BodyVolumeMm3(Body2 b) { return ((double[])b.GetMassProperties(1.0))[3] / (Sw.MM * Sw.MM * Sw.MM); }

        public static double[] BodyBoxMm(Body2 b) { return ((double[])b.GetBodyBox()).Select(v => v / Sw.MM).ToArray(); }
    }
}
