"""Execute HE-009-R1 before/after cases. Synthetic arrays/oracles, never physical data."""
import argparse
import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import cv2
import numpy as np
from physical_capture import annotate,digest
from benchmark_physical_roi import evaluate

FIXTURE=Path(__file__).parent/'tests/fixtures/he009'


def oracle(image):
    y,x=np.indices(image.shape[:2])
    return image[:,:,0].astype(float)+17*y+3*x+50,(y+2*x)%3!=0


def orientation_case(root,angle):
    image=np.repeat(np.array([[3,8,29,16,41],[14,55,22,81,7],[62,9,33,18,95]],np.uint8)[:,:,None],3,axis=2)
    path=root/'asymmetric.png';cv2.imwrite(str(path),image)
    row=dict(image=path.name,sha256=digest(path),scene_id='SYNTHETIC',geometry_id='SYNTHETIC',object_id='SYNTHETIC',
        repetition_id=0,timestamp='SYNTHETIC',device={'kind':'SYNTHETIC'},lighting='SYNTHETIC',reference_cm=40,
        uncertainty_cm=1,measurement_basis='OPTICAL_AXIS_Z_ROI_REFERENCE',camera_reference='SYNTHETIC',instrument='SYNTHETIC',
        roi=[1,0,4,2],measured_pixel=[2,1],intrinsics=None,image_metadata={'rotation_degrees':angle})
    index=dict(data_kind='SYNTHETIC_PHYSICAL_ROI',records=[row])
    oriented=np.rot90(image,-angle//90);depth,mask=oracle(oriented)
    aligned=np.rot90(depth,angle//90);valid=np.rot90(mask,angle//90)
    expected=float(np.median(aligned[0:2,1:4][valid[0:2,1:4]]))
    class Adapter:
        identity='SYNTHETIC_ORIENTATION_ORACLE'
        def __init__(self):self.inputs=[]
        def infer(self,bgr):
            self.inputs.append(bgr.copy());d,m=oracle(bgr)
            return SimpleNamespace(depth_cm=d,validity=m,measurement_basis='OPTICAL_AXIS_DEPTH',latency_ms={})
    adapter=Adapter();result=evaluate(index,root,adapter)
    actual=result['rows'][0]['prediction_cm']
    return dict(angle=angle,expected_median=expected,actual_median=actual,
        expected_input_shape=list(oriented.shape),actual_input_shape=list(adapter.inputs[0].shape) if adapter.inputs else None,
        input_matches=bool(adapter.inputs and np.array_equal(adapter.inputs[0],oriented)),
        passed=actual==expected and bool(adapter.inputs and np.array_equal(adapter.inputs[0],oriented)))


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    if a.output.exists():raise FileExistsError(a.output)
    result={'data_kind':'SYNTHETIC_REPRODUCTION_ONLY'}
    with tempfile.TemporaryDirectory(prefix='HE009-R1-') as t:
        result['orientation']=[orientation_case(Path(t),angle) for angle in (0,90,180,270)]
    labels=json.loads((FIXTURE/'annotations.json').read_text());missing=copy.deepcopy(labels[:1]);del missing[0]['reference_cm']
    try:
        index=annotate(FIXTURE,missing)
        result['missing_explicit_gt']={'accepted':True,'used_reference_cm':index['records'][0]['reference_cm']}
    except Exception as e:result['missing_explicit_gt']={'accepted':False,'error':type(e).__name__+': '+str(e)}
    unavailable=[dict(sample_id=x['sample_id'],status='UNMEASURABLE',reason='SYNTHETIC_FAILED_MEASUREMENT') for x in labels]
    class NoInference:
        identity='MUST_NOT_RUN'
        calls=0
        def infer(self,image):self.calls+=1;raise AssertionError('Inference on zero measurements')
    adapter=NoInference()
    try:
        index=annotate(FIXTURE,unavailable);report=evaluate(index,FIXTURE,adapter)
        result['zero_measurements']=dict(index_saved=True,records=len(index['records']),unavailable=len(index['unavailable_records']),
            status=report['status'],inference_calls=adapter.calls,has_accuracy_metrics='summary' in report)
    except Exception as e:result['zero_measurements']=dict(index_saved=False,error=type(e).__name__+': '+str(e),inference_calls=adapter.calls)
    a.output.write_text(json.dumps(result,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    print(json.dumps(result,indent=2))


if __name__=='__main__':main()
