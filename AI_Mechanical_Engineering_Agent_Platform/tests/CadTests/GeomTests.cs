using System;
using CadKernel;
using Xunit;

namespace CadTests
{
    public class GeomTests
    {
        static double[] EvalSample(double px, double py, double pz, double nx, double ny, double nz)
        {
            return new[] { px, py, pz, 0, 0, 0, 0, 0, 0, 0, 0, 0, nx, ny, nz };
        }

        [Fact]
        public void CylinderOrientationDistinguishesConcaveHoleFromConvexShaft()
        {
            // 沿 Z 轴圆柱: 轴心 (0.01, 0.02, 0), 半径 0.005 m; 面上取点 (0.015, 0.02, 0.004)
            double[] cyl = { 0.01, 0.02, 0, 0, 0, 1, 0.005 };
            // 曲面法向朝外 (+X): FaceInSurfaceSense=false → 朝外 (外圆 > 0); FaceInSurfaceSense=true → 反向朝内 (孔壁 < 0)
            double[] outward = EvalSample(0.015, 0.02, 0.004, 1, 0, 0);
            Assert.True(Geom.CylinderOrientation(cyl, outward, faceInSurfaceSense: false) > 0);
            Assert.True(Geom.CylinderOrientation(cyl, outward, faceInSurfaceSense: true) < 0);

            // 曲面法向朝内 (-X): FaceInSurfaceSense=false → 孔壁 (< 0); FaceInSurfaceSense=true → 外圆 (> 0)
            double[] inward = EvalSample(0.015, 0.02, 0.004, -1, 0, 0);
            Assert.True(Geom.CylinderOrientation(cyl, inward, faceInSurfaceSense: false) < 0);
            Assert.True(Geom.CylinderOrientation(cyl, inward, faceInSurfaceSense: true) > 0);
        }

        [Fact]
        public void CylinderOrientationRejectsInvalidOrDegenerateInputs()
        {
            double[] validSample = EvalSample(1, 0, 0, 1, 0, 0);
            Assert.True(double.IsNaN(Geom.CylinderOrientation(null, validSample, false)));
            Assert.True(double.IsNaN(Geom.CylinderOrientation(new[] { 0.0, 0, 0, 0, 0, 1 }, validSample, false)));
            Assert.True(double.IsNaN(Geom.CylinderOrientation(new[] { 0.0, 0, 0, 0, 0, 1, 0 }, validSample, false)));
            Assert.True(double.IsNaN(Geom.CylinderOrientation(new[] { 0.0, 0, 0, 0, 0, 0, 0.01 }, validSample, false)));
            Assert.True(double.IsNaN(Geom.CylinderOrientation(new[] { 0.0, 0, 0, 0, 0, 1, 0.01 }, new double[6], false)));
            Assert.True(double.IsNaN(Geom.CylinderOrientation(new[] { double.NaN, 0, 0, 0, 0, 1, 0.01 }, validSample, false)));
        }

        [Fact]
        public void VectorAndUnitHelpersAreConsistent()
        {
            Assert.Equal(25.0, Geom.Mm(0.025), 9);
            Assert.Equal(new[] { 10.0, -20.0, 30.0 }, Geom.Mm(new[] { 0.01, -0.02, 0.03 }));
            Assert.Equal(new[] { 1.0, 0.0, -2.5 }, Geom.R6(1.0000001, -0.0, -2.5));
            Assert.Equal(32.0, Geom.Dot(new[] { 1.0, 2.0, 3.0 }, new[] { 4.0, 5.0, 6.0 }), 9);
            Assert.Equal(new[] { -3.0, 2.0, 1.0 }, Geom.Sub(new[] { 1.0, 5.0, 7.0 }, new[] { 4.0, 3.0, 6.0 }));
            Assert.Equal(5.0, Geom.Dist2(new[] { 1.0, 2.0 }, new[] { 4.0, 6.0 }), 9);
        }

        [Fact]
        public void XfPointSegDistAndConcaveMatchExpectedGeometry()
        {
            // 绕 Z 旋转 90° + 平移 (1, 2, 3) + 比例 2
            double[] xf = { 0, 1, 0, -1, 0, 0, 0, 0, 1, 1, 2, 3, 2, 0, 0, 0 };
            double[] q = Geom.XfPoint(xf, new[] { 1.0, 0.0, 0.5 });
            Assert.Equal(1.0, q[0], 9);
            Assert.Equal(4.0, q[1], 9);
            Assert.Equal(4.0, q[2], 9);

            Assert.Equal(3.0, Geom.SegDist(2, 3, 0, 0, 4, 0), 9);
            Assert.Equal(5.0, Geom.SegDist(-3, 4, 0, 0, 4, 0), 9);
            Assert.Equal(5.0, Geom.SegDist(3, 4, 0, 0, 0, 0), 9);

            double[] axisZ = { 0, 0, 0, 0, 0, 1, 0.01 };
            Assert.True(Geom.Concave(new[] { 0.01, 0, 0.02 }, new[] { -1.0, 0, 0 }, axisZ));
            Assert.False(Geom.Concave(new[] { 0.01, 0, 0.02 }, new[] { 1.0, 0, 0 }, axisZ));
        }
    }
}
