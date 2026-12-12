from pathlib import Path
import hashlib,importlib.util,json,tempfile,shutil,zipfile,sys,fcntl,pytest,os
if not os.environ.get('KOWALSKI_AUDIT_UPDATE_DIR') or not os.environ.get('KOWALSKI_AUDIT_ORIGINAL_ZIP'):
    pytest.skip('Set KOWALSKI_AUDIT_UPDATE_DIR and KOWALSKI_AUDIT_ORIGINAL_ZIP for optional overlay checks.',allow_module_level=True)
BUNDLE=Path(os.environ['KOWALSKI_AUDIT_UPDATE_DIR'])
spec=importlib.util.spec_from_file_location('update_module',BUNDLE/'apply_update.py');u=importlib.util.module_from_spec(spec);spec.loader.exec_module(u)

def tiny(tmp_path):
 root=tmp_path/'repo';bundle=tmp_path/'bundle';root.mkdir();(bundle/'payload').mkdir(parents=True)
 (root/'llmstack_config.json').write_text(json.dumps({'runtime_mode':'managed_local','active_model':'bonsai-ternary','local_user_setting':'keep'}))
 rows=[]
 for name,before,after in [('one.txt',b'old one',b'new one'),('sub/two.txt',None,b'new two')]:
  p=bundle/'payload'/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(after)
  if before is not None:(root/name).write_bytes(before)
  rows.append({'path':name,'before_sha256':u.digest(before) if before else None,'after_sha256':u.digest(after),'mode':0o644})
 (bundle/'update-manifest.json').write_text(json.dumps({'format_version':1,'revision':'2.1-audit','files':rows}))
 return root,bundle

def test_update_and_idempotence_preserve_config_and_environment(tmp_path):
 root,bundle=tiny(tmp_path);before=(root/'llmstack_config.json').read_bytes();(root/'env').mkdir();(root/'env/sentinel').write_text('KEEP')
 r=u.apply(str(root),bundle);assert r['files_changed']==2 and r['configuration_unchanged']
 assert (Path(r['backup_directory'])/'originals/one.txt').read_bytes()==b'old one'
 assert (root/'llmstack_config.json').read_bytes()==before and (root/'env/sentinel').read_text()=='KEEP'
 assert u.apply(str(root),bundle)['status']=='already applied'

def test_unknown_edit_refuses_before_any_write(tmp_path):
 root,bundle=tiny(tmp_path);(root/'one.txt').write_text('mine')
 with pytest.raises(ValueError,match='Unrecognized/local edit'):u.apply(str(root),bundle)
 assert not (root/'sub/two.txt').exists() and (root/'one.txt').read_text()=='mine'

def test_corrupt_payload_refuses_before_any_write(tmp_path):
 root,bundle=tiny(tmp_path);(bundle/'payload/sub/two.txt').write_text('bad')
 with pytest.raises(ValueError,match='Payload hash mismatch'):u.apply(str(root),bundle)
 assert (root/'one.txt').read_text()=='old one'

def test_active_lifecycle_lock_refuses(tmp_path):
 root,bundle=tiny(tmp_path);(root/'.local').mkdir()
 with (root/'.local/kowalski-session.lock').open('w') as f:
  fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
  with pytest.raises(ValueError,match='running'):u.apply(str(root),bundle)
 assert (root/'one.txt').read_text()=='old one'

def test_symlink_destination_refuses(tmp_path):
 root,bundle=tiny(tmp_path);outside=tmp_path/'external';outside.mkdir();(root/'sub').symlink_to(outside,target_is_directory=True)
 with pytest.raises(ValueError,match='symlink'):u.apply(str(root),bundle)
 assert (root/'one.txt').read_text()=='old one' and list(outside.iterdir())==[]

def test_config_payload_disallowed(tmp_path):
 root,bundle=tiny(tmp_path);p=bundle/'update-manifest.json';m=json.loads(p.read_text());m['files'][0]['path']='llmstack_config.json';p.write_text(json.dumps(m))
 with pytest.raises(ValueError,match='Configuration'):u.apply(str(root),bundle)

def test_rollback_on_write_error(tmp_path,monkeypatch):
 root,bundle=tiny(tmp_path);real=u.atomic_write
 def broken(path,data,mode):
  if path.name=='two.txt':raise OSError('synthetic disk failure')
  return real(path,data,mode)
 monkeypatch.setattr(u,'atomic_write',broken)
 with pytest.raises(OSError,match='synthetic disk'):u.apply(str(root),bundle)
 assert (root/'one.txt').read_text()=='old one' and not (root/'sub/two.txt').exists()

def test_actual_overlay_on_original_distribution_with_custom_config(tmp_path):
 with zipfile.ZipFile(os.environ['KOWALSKI_AUDIT_ORIGINAL_ZIP']) as z:z.extractall(tmp_path)
 root=tmp_path/'kowalski-unified';p=root/'llmstack_config.json';config=json.loads(p.read_text());config['active_model']='qwen38-iq2s';config['dev_root']='./my-preserved-workspace';p.write_text(json.dumps(config,indent=1));before=p.read_bytes()
 r=u.apply(str(root),BUNDLE);assert r['status']=='applied' and p.read_bytes()==before
 manifest=json.loads((BUNDLE/'update-manifest.json').read_text())
 for row in manifest['files']:assert u.digest((root/row['path']).read_bytes())==row['after_sha256']
 assert u.apply(str(root),BUNDLE)['status']=='already applied'
