import SwiftUI

struct PhysicalCapturePanel: View {
    @ObservedObject var capture: PhysicalCaptureController
    @State private var scene="pilot-room-1"
    @State private var geometry="tripod-setup-1"
    @State private var reference="40"
    var body: some View {
        VStack(spacing:3) {
            Text("HE009 · \(capture.sessionID)").font(.caption2)
            Text("\(capture.count) mẫu · \(capture.status)").font(.caption)
            TextField("Scene",text:$scene);TextField("Geometry/setup",text:$geometry)
            TextField("Measured optical Z cm (hint)",text:$reference).keyboardType(.decimalPad)
            HStack {
                Button("CHỤP") {capture.capture(scene:scene,geometry:geometry,reference:reference)}
                Button("XUẤT") {capture.export()}
            }
        }.padding(8).frame(width:300).background(Color.black.opacity(0.9)).foregroundColor(.orange)
    }
}
