// WebAuthn PRF only: no plaintext or convenience-key fallback.
// PRF output is transient JS memory and is not proof of hardware binding.
import type {Remembered} from './privateRecords.ts';
type PrfOutput={prf?:{enabled?:boolean;results?:{first?:ArrayBuffer}}};
const random=()=>crypto.getRandomValues(new Uint8Array(32));
export function passkeyAvailable(){return isSecureContext&&!!window.PublicKeyCredential&&!!navigator.credentials&&!/^\d+\.\d+\.\d+\.\d+$/.test(location.hostname)&&!location.hostname.includes(':')}
export function requireVerifiedPrf(assertion:PublicKeyCredential,credentialId:Uint8Array){
 const response=assertion.response as AuthenticatorAssertionResponse;
 const flags=new Uint8Array(response.authenticatorData??new ArrayBuffer(0))[32]??0;
 if((flags&5)!==5||!new Uint8Array(assertion.rawId).every((x,i)=>x===credentialId[i])||assertion.rawId.byteLength!==credentialId.length)throw new Error('Authenticator did not verify this user and credential');
 const output=(assertion.getClientExtensionResults() as PrfOutput).prf?.results?.first;
 if(!(output instanceof ArrayBuffer)||output.byteLength!==32)throw new Error('This authenticator/browser does not provide PRF unlock. Use the vault passphrase.');
 return new Uint8Array(output);
}
export async function evaluatePrf(credentialId:Uint8Array,salt:Uint8Array){
 if(!passkeyAvailable())throw new Error('Passkey unlock unavailable. Use the vault passphrase.');
 if(credentialId.length===0||credentialId.length>1024||salt.length!==32)throw new Error('Invalid saved credential');
 const result=await navigator.credentials.get({publicKey:{challenge:random(),allowCredentials:[{type:'public-key',id:credentialId.slice()}],userVerification:'required',timeout:60000,extensions:{prf:{eval:{first:salt.slice()}}} as AuthenticationExtensionsClientInputs}});
 if(!result||result.type!=='public-key')throw new Error('Passkey verification cancelled');
 return requireVerifiedPrf(result as PublicKeyCredential,credentialId);
}
export async function enrollPrf():Promise<Pick<Remembered,'credentialId'|'salt'>&{prf:Uint8Array}>{
 if(!passkeyAvailable())throw new Error('Passkey unlock unavailable. Use the vault passphrase.');
 const salt=random();
 const result=await navigator.credentials.create({publicKey:{challenge:random(),rp:{name:'StillPoint reader'},user:{id:random(),name:'StillPoint offline vault',displayName:'StillPoint offline vault'},pubKeyCredParams:[{type:'public-key',alg:-7},{type:'public-key',alg:-257}],authenticatorSelection:{residentKey:'preferred',userVerification:'required'},attestation:'none',timeout:60000,extensions:{prf:{}} as AuthenticationExtensionsClientInputs}});
 if(!result||result.type!=='public-key')throw new Error('Passkey registration cancelled');
 const credentialId=new Uint8Array((result as PublicKeyCredential).rawId);
 // Always require a verified assertion; creation may not produce PRF output.
 const prf=await evaluatePrf(credentialId,salt);
 return {credentialId,salt,prf};
}
