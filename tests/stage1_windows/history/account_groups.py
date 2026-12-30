"""D5 account groups. Four physical slots, two additional isolated Windows member stores."""
import uuid
from history import HistoryBatch,s,require,write_new,rows,damaged,ROOTS,LABELS,PAIR,OTHER,HERE

s.APP=s.live.APP=s.mixed.APP='com.iamlouis.envelope.mdg05'
s.mixed.COMPONENT=s.APP+'/com.iamlouis.envelope.Net01'
EXTRA=('C-W','D-W')
ALL=(*LABELS,*EXTRA)
START=(*ROOTS,*EXTRA)
POLICIES=('normal','verified','consensus')


class GroupHistoryBatch(HistoryBatch):
    def call(self,d,op,**kwargs):
        if d in EXTRA:
            r=self.command(d,op,**kwargs)
            if d in self.active:
                require(all(self.active[d][k]==r[k] for k in ('account','key','device')) and r['primary'],'extra identity')
                self.active[d]=r
            return r
        return super().call(d,op,**kwargs)

    def key_for(self,d):
        return self.active[d]['account']

    def local_action(self,d,kind,**kw):
        r=self.call(d,'group',kind=kind,**kw)
        require(set(r['sent'])<=set(self.ids),'unexpected send '+d+' '+kind)
        return r

    def refuse(self,d,kind,**kw):
        old=self.call(d,'rows',snapshot=True)
        r=self.local_action(d,kind,reject=True,negative=True,snapshot=True,**kw)
        require(rows(r)==rows(old) and r['groups']==old['groups'] and r['proofs']==old['proofs'] and
                r.get('denied') in ('EnvelopeNativeException','AndroidMultiDeviceRejected','SecureStoreException','FormatException'),
                'denial '+d+' '+kind+' '+str(r.get('denied')))

    def turn(self,d,kind,devices,**kw):
        dest=[x for x in devices if x!=d]
        result=self.exchange(d,'group',dest,kind=kind,**kw)
        gid=kw.get('gid',result.get('gid'))
        self.log('group_turn',dict(actor=d,kind=kind,targets=dest,gid=gid,marker=kw.get('value')))
        return gid

    def snapshot(self,devices):
        return {d:self.call(d,'rows',detail=True,snapshot=True) for d in devices}

    def compare(self,replies,gid,expected):
        groups=[r['groups'][gid] for r in replies.values()]
        for g in groups:
            require(g['members']==expected and g['active'] and g['epoch']==len(g['log']),'membership')
            require(all(g[k]==groups[0][k] for k in g if k!='trusted'),'control divergence')

    def scenario(self):
        self.next_store(EXTRA,initial=True)
        for d in EXTRA:self.urls[d]=self.local_url
        self.cards={}
        self.gids=[]
        with self.sessions('enroll',ALL):
            self.seq.update(dict.fromkeys(EXTRA,0))
            for d in START:
                r=self.call(d,'root',detail=True,history=True)
                self.enroll(d,r)
                self.cards[d]=self.contacts[d]=r['roster']['root_contact']
                if d in ROOTS:self.roster(d,r,1,1)
                else:require(r['version']==1 and [x['device_contact']['key_id'] for x in r['roster']['devices']]==[r['key']],'extra roster')
            for d in START:
                for t in START:
                    if d!=t:self.call(d,'add',contact=self.cards[t],remark='test-'+t)
            for d in ROOTS:self.link(d,2)
        prior=dict(self.names)
        standard=(*LABELS,'C-W')
        for policy in POLICIES:
            with self.sessions(policy,ALL):
                self.seq.update(dict.fromkeys(EXTRA,0))
                for owner in ROOTS:
                    peer=OTHER[owner]
                    mate=PAIR[owner]
                    invitees=[self.key_for(peer),self.key_for('C-W')]
                    self.refuse(owner,'create',policy=policy,value='few',users=invitees[:1])
                    gid=self.turn(owner,'create',standard,policy=policy,value=policy+'-'+owner,users=invitees)
                    self.gids.append((owner,policy,gid))
                    self.refuse(peer,'text',gid=gid,value='pending')
                    self.turn(PAIR[peer],'accept',standard,gid=gid)
                    self.turn('C-W','accept',standard,gid=gid)
                    self.refuse(peer,'rename',gid=gid,value='invalid')
                    self.turn(mate,'rename',standard,gid=gid,value='group-'+policy+'-'+owner)
                    self.turn(owner,'avatar',standard,gid=gid,value='avatar-'+owner)
                    self.turn(owner,'invite',ALL,gid=gid,users=[self.key_for('D-W')])
                    self.turn('D-W','accept',ALL,gid=gid)
                    expected={self.key_for(d):'active' for d in START}
                    if policy=='consensus':
                        expected[self.key_for('D-W')]='accepted'
                        self.compare(self.snapshot(ALL),gid,expected)
                        self.refuse('D-W','text',gid=gid,value='not admitted')
                        self.refuse(owner,'endorse',gid=gid,value=self.key_for('D-W'))
                        self.turn(peer,'endorse',ALL,gid=gid,value=self.key_for('D-W'))
                        expected[self.key_for('D-W')]='active'
                    self.compare(self.snapshot(ALL),gid,expected)
                    self.refuse(peer,'remove',gid=gid,value=self.key_for('C-W'))
                    self.turn(owner,'remove',ALL,gid=gid,value=self.key_for('D-W'))
                    expected[self.key_for('D-W')]='removed'
                    self.compare(self.snapshot(ALL),gid,expected)
                    self.refuse('D-W','text',gid=gid,value='removed')
                    audience=standard
                    if policy=='verified':
                        audience=LABELS
                        for d in (owner,PAIR[peer]):
                            self.refuse(d,'text',gid=gid,value='no trust')
                            self.local_action(d,'trust',gid=gid,value=self.key_for(OTHER[d]))
                        self.refuse(mate,'text',gid=gid,value='no inherited trust')
                    self.turn(owner,'text',audience,gid=gid,value=uuid.uuid4().hex)
                    self.turn(PAIR[peer],'file',audience,gid=gid,value=uuid.uuid4().hex)
                    if policy=='verified':
                        self.local_action(owner,'untrust',gid=gid,value=self.key_for(peer))
                        self.refuse(owner,'file',gid=gid,value=uuid.uuid4().hex)
                        self.local_action(owner,'trust',gid=gid,value=self.key_for(peer))
        with self.sessions('offline',ALL):
            self.seq.update(dict.fromkeys(EXTRA,0))
            for d,policy,gid in self.gids:
                other=OTHER[d]
                for kind in ('sealtext','seal'):
                    w=self.local_action(d,kind,gid=gid,value=uuid.uuid4().hex)['wire']
                    self.check_import('D-W','open',w,'rejected')
                    self.check_import(other,'open',damaged(w),'rejected')
                    self.check_import('C-W','open',w,'rejected' if policy=='verified' else 'ok')
                    for x in [other,PAIR[other]]:
                        self.check_import(x,'open',w,'ok')
                        self.check_import(x,'open',w,'rejected')
            self.snapshot(ALL)
        backups={}
        before={}
        with self.sessions('archive',ALL):
            self.seq.update(dict.fromkeys(EXTRA,0))
            for d in ALL:
                r=self.call(d,'archive',snapshot=True,detail=True)
                backups[d]=r['wire']
                before[d]=r
                require(len(r['groups'])==6,'group count')
            for d in ROOTS:
                self.check_import(d,'restore',backups[PAIR[OTHER[d]]],'rejected',snapshot=True)
                self.check_import(d,'restore',backups[PAIR[d]],'rejected',wrong=True,snapshot=True)
                self.check_import(d,'restore',damaged(backups[PAIR[d]]),'rejected',snapshot=True)
        old={d:self.active.pop(d) for d in ROOTS}
        self.next_store(ROOTS)
        with self.sessions('recover',ROOTS):
            for d in ROOTS:
                r=self.call(d,'root',detail=True,history=True,prior=prior[d])
                self.enroll(d,r)
                require(r['account']==old[d]['account'] and r['version']==3,'recovery')
                r=self.call(d,'revoke',device=old[d]['device'],detail=True)
                require(r['version']==4 and old[d]['device'] in r['roster']['revoked_device_ids'],'revoke')
                for _ in range(2):
                    r=self.check_import(d,'restore',backups[PAIR[d]],'ok',prior=prior[d],snapshot=True)
                    require(rows(r)==rows(before[PAIR[d]]) and len(r['groups'])==6,'merge '+d)
        with self.sessions('restored',ALL):
            self.seq.update(dict.fromkeys(EXTRA,0))
            self.snapshot(ALL)
            for d,policy,gid in self.gids:
                if policy=='verified':
                    self.refuse(d,'text',gid=gid,value='restore no trust')
                    self.local_action(d,'trust',gid=gid,value=self.key_for(OTHER[d]))
                self.turn(d,'text',LABELS if policy=='verified' else standard,gid=gid,value=uuid.uuid4().hex)
            self.snapshot(ALL)
        print('completed',len(self.ids),flush=True)


if __name__=='__main__':
    root=s.run.ROOT
    s.main(GroupHistoryBatch,[*HERE.glob('*.py'),*HERE.glob('*.cs'),*HERE.glob('*.dart'),HERE.parent/'files/storage.dart',
        *[root/'apps/envelope_app/lib'/name for name in ['device_groups.dart','device_files.dart','main.dart','android_db_store.dart',
            'android_multi_device.dart','android_relay_ha_store.dart']],
        root/'crates/envelope-core/src/multidevice/groups.rs',root/'crates/envelope-core/src/multidevice.rs',
        *[root/'apps/envelope_windows/Envelope.Windows.Core/Application'/('EnvelopeClientEngine.'+x+'cs')
          for x in ('','Files.','DeviceFiles.','MultiDevice.','Groups.','DeviceGroups.','OfflineGroups.')]])

