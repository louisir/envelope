"""Prepare the existing D7 lab variant with bounded test-only state inspection."""
from pathlib import Path
import subprocess
import sys

work=Path(sys.argv[1]).resolve(strict=True)
subprocess.run([sys.executable,'-B',str(Path(__file__).resolve().parents[1]/'net01/android/prepare.py'),
                str(work),'--automatic'],check=True)
lib=work/'phone/lib'
for name,old,new in [
    ('android_db_store.dart','Future<List<Map<String,Object?>>> netRows(String table) => _getDb().query(table);',
     """Future<List<Map<String,Object?>>> netRows(String table) => _getDb().query(table);
  Future<List<Map<String,Object?>>> netSummary(String table) => _getDb().query(table,
    columns: table=='relay_ha_outbox'
      ? const ['envelope_id','recipient_key_id','storage_state','delivery_state']
      : table=='relay_ha_result_outbox' ? const ['envelope_id'] : null);"""),
    ('sync.dart',"db.netRows('relay_ha_outbox')","db.netSummary('relay_ha_outbox')"),
    ('sync.dart',"db.netRows('relay_ha_result_outbox')","db.netSummary('relay_ha_result_outbox')"),
    ('history.dart',"final data=Uint8List.fromList(List.generate(q['size'],(i)=>(i*73+seed[i%32])&255));",
     """final data=Uint8List(q['size'] as int);
      for(int i=0;i<data.length;i++){data[i]=(i*73+seed[i%32])&255;}""")]:
    p=lib/name
    text=p.read_text('utf8')
    if text.count(old)!=1:
        raise ValueError(name)
    p.write_text(text.replace(old,new),'utf8')

