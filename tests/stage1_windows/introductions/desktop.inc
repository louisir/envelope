        if(op.StartsWith("intro",StringComparison.Ordinal))
        {
            string[] Keys()=>engine.State.Contacts.Select(x=>x.KeyId).Order().ToArray();
            r["before"]=Keys();
            if(op=="introPublish"){
                var result=await engine.PublishIntroSessionAsync(q.GetProperty("ttl").GetUInt64());
                r["session"]=result.SessionId;
                r["expires"]=result.ExpiresAtUnixMs;
                r["payload"]=IntroPayloadCodec.Encode(result.OwnerBundle.BundleJson,result.SessionId,result.ServerUrl);
            } else if(op!="introState"){
                var decoded=IntroPayloadCodec.Decode(Arg("payload"));
                Check(decoded.SessionId==Arg("session") && decoded.ServerUrl=="https://127.0.0.1:1/","lab service");
                if(op=="introPoll"){
                    var result=await engine.PollIntroSessionAsync(decoded.SessionId!,decoded.ServerUrl!);
                    if(result!=null){
                        Check(result.ResponderBundle.KeyId==targets.Single(),"response");
                        var peer=await engine.ImportContactAsync(result.ResponderBundle.BundleJson);
                        r["peer"]=peer.KeyId;
                    }
                } else if(op=="introExpired"){
                    try { native.VerifyIntroBundle(decoded.BundleJson); }
                    catch(EnvelopeNativeException e){r["refused"]=e.GetType().Name;}
                } else {
                    Check(native.VerifyIntroBundle(decoded.BundleJson).KeyId==targets.Single(),"owner");
                    var peer=await engine.ImportContactAsync(decoded.BundleJson);
                    r["peer"]=peer.KeyId;
                    BlockIntro=op=="introFail";
                    try {
                        await engine.RespondIntroSessionAsync(decoded.SessionId!,decoded.ServerUrl!);
                    } catch(Exception e) when(e is not OperationCanceledException){
                        r["refused"]=e is EnvelopeHaServerException ha?ha.Code:e.GetType().Name;
                    } finally {BlockIntro=false;}
                }
            }
            r["after"]=Keys();
            return;
        }
