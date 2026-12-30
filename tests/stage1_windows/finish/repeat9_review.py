from pathlib import Path
import sys
from guarded_review import report, verify as guarded
from same_restore_review import verify as restore
from namesake_review import verify as namesake
from watermark_review import verify as watermark
from limit_review import verify as limit

if __name__=='__main__':
    report({'restore':restore,'guarded':guarded,'namesake':namesake,'watermark':watermark,
            'limitA':limit,'limitW':limit}[Path(sys.argv[1]).name.split('_')[0]])
