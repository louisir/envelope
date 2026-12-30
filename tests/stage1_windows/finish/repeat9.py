"""Repeat the original six scenarios with the same recipient-side fixes."""
from pathlib import Path
import sys
from receipt_run import run
from guard_round import guarded
from same_restore import same_restore
from namesake import namesake
from limit import limit
from watermark import watermark

CASES={'restore':same_restore,'guarded':guarded,'namesake':namesake,
       'limitA':limit,'limitW':limit,'watermark':watermark}

if __name__=='__main__':
    run(CASES[Path(sys.argv[2]).name.split('_')[0]])
