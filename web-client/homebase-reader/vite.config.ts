import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';
import {resolve} from 'node:path';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
const readerDir=fileURLToPath(new URL('.',import.meta.url));
const cert=process.env.DEV_SSL_CERT,key=process.env.DEV_SSL_KEY;
const https=cert&&key?{cert:readFileSync(resolve(cert)),key:readFileSync(resolve(key))}:undefined;

// Experimental reader on a dedicated origin. Build-generated static allowlist;
// never runtime-cache requests, Homebase responses, or decrypted objects.
export default defineConfig(({mode})=>({
 resolve:{dedupe:['react','react-dom']},
 plugins:[react(),{
  name:'reader-shell',
  apply:'build',
  generateBundle(_options,bundle){
   const icons=[256,512].map(size=>({src:'icon-'+size+'.png',sizes:size+'x'+size,type:'image/png',purpose:'any'}));
   const manifest=JSON.stringify({id:'./',name:mode==='main'?'StillPoint Mobile':'StillPoint Mobile (read-only)',short_name:'StillPoint',start_url:'./',scope:'./',display:'standalone',background_color:'#f5f7fb',theme_color:'#245ea8',icons});
   for(const size of [256,512])this.emitFile({type:'asset',fileName:'icon-'+size+'.png',source:readFileSync(resolve(readerDir,'../../sp/assets/icons/linux-png/stillpoint-'+size+'x'+size+'.png'))});
   this.emitFile({type:'asset',fileName:'manifest.webmanifest',source:manifest});
   const files=[...new Set(['index.html','manifest.webmanifest',...icons.map(i=>i.src),...Object.keys(bundle).filter(p=>/\.(?:html|js|css|png|webmanifest)$/.test(p))])].sort();
   const version=createHash('sha256').update(files.map(p=>p+JSON.stringify(!bundle[p]?readFileSync(resolve(readerDir,p),'utf8'):bundle[p].type==='asset'?bundle[p].source:bundle[p].code)).join('\n')).digest('hex').slice(0,16);
   this.emitFile({type:'asset',fileName:'sw.js',source:`
const PREFIX='stillpoint-reader-shell-';
const CACHE=PREFIX+${JSON.stringify(version)};
const SCOPE=self.registration.scope;
const URLS=${JSON.stringify(files)}.map(p=>new URL(p,SCOPE).href);
const INDEX=new URL('index.html',SCOPE).href;
self.addEventListener('install',event=>event.waitUntil(caches.open(CACHE).then(c=>c.addAll(URLS))));
self.addEventListener('activate',event=>event.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(k=>k.startsWith(PREFIX)&&k!==CACHE).map(k=>caches.delete(k))))));
self.addEventListener('fetch',event=>{
 const req=event.request;
 if(req.method!=='GET')return;
 const url=req.url;
 const target=req.mode==='navigate'&&(url===SCOPE||url===INDEX)?INDEX:URLS.includes(url)?url:null;
 if(target)event.respondWith(caches.open(CACHE).then(c=>c.match(target)).then(r=>r||fetch(req)));
});
`});
  }
 }],
 server:{host:'127.0.0.1',fs:{allow:[resolve(readerDir,'..')]},https:mode==='main'?https:undefined,proxy:mode==='main'?{'/v1/homebase':{target:process.env.DEV_API_PROXY_TARGET||'http://127.0.0.1:8080',changeOrigin:true}}:undefined},
 build:{outDir:mode==='main'?resolve(readerDir,'../dist'):mode==='staging'?'dist-homebase-staging':'dist-homebase-reader',emptyOutDir:true,rollupOptions:{input:resolve(readerDir,'index.html')}}
}));
