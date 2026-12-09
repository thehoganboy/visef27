"""So sánh trực tiếp Spatial Engine từ baseline 49d5fb5 trên tensor giống nhau."""
from pathlib import Path
import shutil
import subprocess
import pytest
from experiment.common.protocol import ROOT, PRODUCTION, SWIFT_SOURCES

@pytest.mark.skipif(not shutil.which("swiftc"), reason="Native Swift comparison")
def test_november_midas_detection(tmp_path):
    baseline = subprocess.check_output(["git","show",
        "49d5fb5ad2a20eba493b94fbb382b697c5de44f1:ios/HorusEyes/Vision/DepthEngine.swift"], cwd=ROOT).decode()
    methods = baseline[baseline.index("    func distToProximity"):]
    methods = methods.replace("CACurrentMediaTime()", "ProcessInfo.processInfo.systemUptime")
    baseline_file = tmp_path / "Baseline.swift"
    baseline_file.write_text("import Foundation\nstruct BaselineMiDaS {\n"
        "let gridW = 48; let gridH = 64\n"
        "let pchip = PchipInterpolator(nodes: Config.calibrationNodes)\n" + methods)
    main = tmp_path / "Comparison.swift"
    main.write_text("""
import Foundation
@main struct Comparison {
    static func main() {
        let old = BaselineMiDaS(), new = MiDaSSpatialAnalysis()
        var tested = 0
        for raw: Float in [560, 650, 800, 1000, 1200, 1500] {
            for kind in 0..<4 {
                var tensor = [Float](repeating: 200, count: 48*64)
                for y in 0..<64 {
                    for x in 0..<48 {
                        let hit = kind == 0 ? (x >= 17 && x < 31 && y >= 15 && y < 48)
                            : kind == 1 ? (x == 23 && y >= 15 && y < 48)
                            : kind == 2 ? (y < 8 && x >= 14 && x < 34)
                            : (x >= 12 && x < 36 && y >= 16 && y < 48)
                        if hit { tensor[y*48+x] = raw }
                    }
                }
                let a = old.evaluateSpatialEngineV8(rawDisparity: tensor,w: 360,h: 480,meanLuma: 100,sourceTimestamp: 1)
                let b = new.evaluateSpatialEngineV8(rawDisparity: tensor,w: 360,h: 480,meanLuma: 100,sourceTimestamp: 1)
                precondition(b.allObstacles.count >= a.allObstacles.count, "Detection regression")
                precondition(!a.isOverheadHazard || b.isOverheadHazard, "Overhead regression")
                if !a.allObstacles.isEmpty { precondition(b.isValid) }
                tested += 1
            }
        }
        let missing = new.evaluateSpatialEngineV8(rawDisparity: [Float](repeating: .nan,count: 3072),
            w:360,h:480,meanLuma:100,sourceTimestamp:1)
        precondition(!missing.isValid && missing.allObstacles.isEmpty)
        print("MIDAS_BASELINE_MATCH", tested, "identical tensor cases; missing depth withheld")
    }
}
""")
    binary = tmp_path / "compare"
    subprocess.run(["swiftc","-O",*[str(PRODUCTION / x) for x in SWIFT_SOURCES],
                    str(baseline_file), str(main), "-o",str(binary)],check=True)
    subprocess.run([str(binary)],check=True)
