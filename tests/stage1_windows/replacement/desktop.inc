        if(op.StartsWith("replace",StringComparison.Ordinal)){
            object InspectIdentity()=>new {
                key=engine.State.Identity!.KeyId,
                contacts=engine.State.Contacts.Count,
                messages=engine.State.Messages.Select(m=>m.EnvelopeId).Order().ToArray(),
                pending=engine.State.PendingEnvelopes.Where(m=>m.Ha?.DeliveryState!=HaDeliveryState.Delivered &&
                    !string.IsNullOrEmpty(m.EnvelopeBase64)).Select(m=>m.EnvelopeId).Order().ToArray(),
                rows=engine.State.PendingEnvelopes.Count,
                results=engine.State.RecipientResultOutbox.Count
            };
            if(op=="replaceStage"){
                HoldPending=true;
                try {
                    var staged=await engine.SendTextAsync(targets.Single(),"pending-"+Guid.NewGuid().ToString("N"));
                    r["staged"]=staged.EnvelopeId;
                } finally {HoldPending=false;}
            }
            r["before"]=InspectIdentity();
            if(op is "replaceCancel" or "replaceConfirm"){
                var phrase=native.GenerateRecoveryPhrase();
                var candidate=native.RecoverIdentity("Next",phrase);
                Check(candidate.KeyId!=engine.State.Identity!.KeyId,"replacement identity");
                r["candidate"]=candidate.KeyId;
                if(op=="replaceCancel"){
                    var refused=false;
                    try {await engine.RestoreIdentityAsync("Next",phrase.Value,replaceExisting:false);}
                    catch(InvalidOperationException){refused=true;}
                    Check(refused,"unconfirmed replacement");
                } else {
                    var identity=await engine.RestoreIdentityAsync("Next",phrase.Value,replaceExisting:true);
                    Check(identity.KeyId==candidate.KeyId,"restore");
                    using var nextVault=new WindowsSecureStore(Path.Combine(root,"vault"));
                    await nextVault.SaveRecoveryPhraseAsync(phrase);
                }
            }
            r["after"]=InspectIdentity();
            return;
        }
