import Foundation

// Hamilton [w,x,y,z], local -> RH world, Z up. Pure research math; no audio/coordinator dependency.
enum InertialGeometry {
    static func quaternion(_ a: [Double]) throws -> [Double] {
        guard a.count == 4, a.allSatisfy({$0.isFinite}) else { throw MathError.invalid }
        let n = sqrt(a.reduce(0) { $0+$1*$1 }); guard n.isFinite,n >= 1e-12 else { throw MathError.invalid }
        return a.map { $0/n }
    }
    enum MathError: Error { case invalid }
    static func rotation(_ q: [Double]) throws -> [Double] {
        let a = try quaternion(q); let w=a[0],x=a[1],y=a[2],z=a[3]
        return [1-2*(y*y+z*z),2*(x*y-z*w),2*(x*z+y*w),
                2*(x*y+z*w),1-2*(x*x+z*z),2*(y*z-x*w),2*(x*z-y*w),2*(y*z+x*w),1-2*(x*x+y*y)]
    }
    static func slerp(_ first: [Double],_ second: [Double],_ t: Double) throws -> [Double] {
        guard t.isFinite, t>=0,t<=1 else { throw MathError.invalid }
        let a=try quaternion(first); var b=try quaternion(second)
        var dot=zip(a,b).reduce(0) { $0+$1.0*$1.1 }
        if dot<0 { b=b.map { -$0 }; dot = -dot }; dot=min(1,max(-1,dot))
        if dot>1-1e-14 { return try quaternion((0..<4).map { a[$0]+t*(b[$0]-a[$0]) }) }
        let angle=acos(dot)
        return (0..<4).map { (sin((1-t)*angle)*a[$0]+sin(t*angle)*b[$0])/sin(angle) }
    }
    static func transpose(_ a: [Double]) -> [Double] { (0..<9).map { a[($0%3)*3+$0/3] } }
    static func multiply(_ a: [Double],_ b: [Double]) -> [Double] {
        var out=[Double](repeating:0,count:9)
        for row in 0..<3 { for column in 0..<3 { for index in 0..<3 {
            out[row*3+column] += a[row*3+index]*b[index*3+column]
        } } }
        return out
    }
    static func vector(_ a: [Double],_ b: [Double]) -> [Double] {
        var out=[Double](repeating:0,count:3)
        for row in 0..<3 { for index in 0..<3 { out[row] += a[row*3+index]*b[index] } }
        return out
    }
    static func intrinsics(_ k: [Double]) throws -> [Double] {
        guard k.count==4,k.allSatisfy({$0.isFinite}),k[0]>0,k[1]>0 else { throw MathError.invalid }
        return [k[0],0,k[2],0,k[1],k[3],0,0,1]
    }
    static func inverse(_ a: [Double]) throws -> [Double] {
        guard a.count==9,a.allSatisfy({$0.isFinite}) else { throw MathError.invalid }
        let out=[a[4]*a[8]-a[5]*a[7],a[2]*a[7]-a[1]*a[8],a[1]*a[5]-a[2]*a[4],
                 a[5]*a[6]-a[3]*a[8],a[0]*a[8]-a[2]*a[6],a[2]*a[3]-a[0]*a[5],
                 a[3]*a[7]-a[4]*a[6],a[1]*a[6]-a[0]*a[7],a[0]*a[4]-a[1]*a[3]]
        let det=a[0]*out[0]+a[1]*out[3]+a[2]*out[6]
        guard abs(det)>1e-12 else { throw MathError.invalid }; return out.map { $0/det }
    }
    static func map(_ a: [Double],_ p: [Double]) throws -> [Double] {
        guard a.count==9,p.count==2 else { throw MathError.invalid }
        let v=vector(a,[p[0],p[1],1]); guard v.allSatisfy({$0.isFinite}),abs(v[2])>1e-12 else { throw MathError.invalid }
        return [v[0]/v[2],v[1]/v[2]]
    }
    static func warp(_ k1: [Double],_ k2: [Double],_ q1: [Double],_ q2: [Double],_ p: [Double]) throws -> [Double] {
        let a=try intrinsics(k2), b=try rotation(q2), c=try rotation(q1), d=try inverse(intrinsics(k1))
        let h=multiply(multiply(multiply(a,transpose(b)),c),d)
        guard p.count==2,vector(h,[p[0],p[1],1])[2]>0 else { throw MathError.invalid }; return try map(h,p)
    }
    static func product(_ a: [Double],_ b: [Double]) -> [Double] {
        let v=a.flatMap { x in b.map { x*$0 } }; return [v.min()!,v.max()!]
    }
    struct Ground {
        let status: String; var reason: String? = nil
        var optical: Double? = nil; var ray: Double? = nil; var horizontal: Double? = nil
        var bounds: [Double]? = nil; var denominator: [Double]? = nil
        let basis="OPTICAL_AXIS_Z_METERS"; let calibrationStatus="UNVERIFIED"
    }
    static func ground(k: [Double],g: [Double],p: [Double],height h: Double,bounds e: [Double],
                       contact: Bool=false,calibrated: Bool=false,transform: Bool=false,rectified: Bool=false,
                       imuValid: Bool=false,sync: String="UNSYNCED") -> Ground {
        func fail(_ reason: String,_ status: String="UNAVAILABLE") -> Ground { Ground(status: status,reason: reason) }
        if !contact { return fail("GROUND_CONTACT_UNVERIFIED") }
        if !calibrated || !transform || !rectified { return fail("CALIBRATION_MISSING") }
        if !imuValid || !["HELD","INTERPOLATED"].contains(sync) { return fail("IMU_UNSYNCED") }
        do {
            _ = try intrinsics(k)
            guard g.count==3,p.count==2,e.count==10,(g+p+[h]+e).allSatisfy({$0.isFinite}),e.allSatisfy({$0>=0}) else { return fail("INVALID_INPUT") }
            if abs(sqrt(g.reduce(0) { $0+$1*$1 })-1)>1e-5 { return fail("GRAVITY_NOT_UNIT") }
            if h<=0 || h-e[0]<=0 { return fail("HEIGHT") }
            if k[0]-e[1]<=0 || k[1]-e[2]<=0 { return fail("INTRINSICS") }
            let r=[(p[0]-k[2])/k[0],(p[1]-k[3])/k[1],1.0]
            let d=(0..<3).reduce(0) { $0+g[$1]*r[$1] }; if d<=0 { return fail("RAY_ABOVE_GROUND") }
            let rx=product([p[0]-k[2]-e[5]-e[3],p[0]-k[2]+e[5]+e[3]],[1/(k[0]+e[1]),1/(k[0]-e[1])])
            let ry=product([p[1]-k[3]-e[6]-e[4],p[1]-k[3]+e[6]+e[4]],[1/(k[1]+e[2]),1/(k[1]-e[2])])
            let dg=2*sin(min(Double.pi,e[7]+e[8]*e[9])/2)
            let ranges=[rx,ry,[1.0,1.0]].enumerated().map { i,v in product([max(-1,g[i]-dg),min(1,g[i]+dg)],v) }
            let low=ranges.reduce(0) { $0+$1[0] }, high=ranges.reduce(0) { $0+$1[1] }
            if low<=0 { return fail("HORIZON_UNCERTAINTY","UNKNOWN") }
            let z=h/d,point=r.map { $0*z }
            let ray=sqrt(point.reduce(0) { $0+$1*$1 })
            let horizontal=sqrt((0..<3).reduce(0) { $0+pow(point[$1]-h*g[$1],2) })
            let bounds=[(h-e[0])/high,(h+e[0])/low]
            if !([z,ray,horizontal]+bounds).allSatisfy({$0.isFinite}) { return fail("NONFINITE") }
            return Ground(status:"VALID_RESEARCH",optical:z,ray:ray,horizontal:horizontal,bounds:bounds,denominator:[low,high])
        } catch { return fail("INVALID_INPUT") }
    }
}
