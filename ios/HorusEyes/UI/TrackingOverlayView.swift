import SwiftUI

struct TrackingOverlayView: View {
    let result: ObstacleDetectionResult?
    let tracks: [MetricObstacleTracker.Track]
    var selectedID: Int? = nil

    var body: some View {
        Canvas { context, size in
            guard let result = result, result.isValid else { return }
            guard result.camWidth > 0, result.camHeight > 0, size.width > 0, size.height > 0 else { return }
            let scale = max(size.width / CGFloat(result.camWidth), size.height / CGFloat(result.camHeight))
            guard scale.isFinite, scale > 0 else { return }
            let ox = (size.width - CGFloat(result.camWidth) * scale) / 2
            let oy = (size.height - CGFloat(result.camHeight) * scale) / 2
            guard ox.isFinite, oy.isFinite else { return }

            var drawn = 0
            let bounds = CGRect(origin: .zero, size: size).insetBy(dx: 6, dy: 6)
            for obstacle in tracks.sorted(by: {
                if ($0.id == selectedID) != ($1.id == selectedID) { return $0.id == selectedID }
                if $0.isCritical != $1.isCritical { return $0.isCritical }
                if $0.isWall != $1.isWall { return !$0.isWall }
                return ($0.distanceCM.isFinite ? $0.distanceCM : .infinity) < ($1.distanceCM.isFinite ? $1.distanceCM : .infinity)
            }) {
                let box = obstacle.box
                let l = ox + box.minX * scale
                let t = oy + box.minY * scale
                let r = ox + box.maxX * scale
                let b = oy + box.maxY * scale
                guard l.isFinite, t.isFinite, r.isFinite, b.isFinite, r > l, b > t else { continue }
                let visible = CGRect(x: l, y: t, width: r - l, height: b - t).intersection(bounds)
                guard !visible.isNull, !visible.isEmpty else { continue }
                let color: Color = obstacle.isCritical ? .red
                    : (obstacle.distanceCM <= Config.distDangerCM ? .orange : .white)
                let leg = min(26, min(visible.width, visible.height) / 2.8)
                let corners: [(x: CGFloat, y: CGFloat, dx: CGFloat, dy: CGFloat)] = [
                    (visible.minX, visible.minY, 1, 1), (visible.maxX, visible.minY, -1, 1),
                    (visible.minX, visible.maxY, 1, -1), (visible.maxX, visible.maxY, -1, -1)
                ]
                var path = Path()
                for (x, y, dx, dy) in corners {
                    path.move(to: CGPoint(x: x + dx * leg, y: y))
                    path.addLine(to: CGPoint(x: x, y: y))
                    path.addLine(to: CGPoint(x: x, y: y + dy * leg))
                }

                context.stroke(path, with: .color(.black.opacity(0.85)), style: StrokeStyle(lineWidth: 4, lineCap: .round, lineJoin: .round))
                context.stroke(path, with: .color(color.opacity(obstacle.isCritical ? 1 : 0.75 + Double(obstacle.confidence) * 0.25)),
                    style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
                drawn += 1
                if drawn == 4 { break }
            }
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }
}
