<script>
  import { onMount } from 'svelte'
  import { glass } from '@millkivey/liquid-glass'

  let { optical,theme,opacity,blur } = $props()
  let schedule=()=>{}
  // The actual refraction library is the same pinned, locally bundled
  // implementation as NEXORA. Limit layers to a few visible major surfaces;
  // no per-row effects or animated optical overlays on chart labels.
  $effect(()=>{ optical;theme;opacity;blur;schedule() })
  onMount(()=>{
    const attached=new Map()
    const reduced=matchMedia('(prefers-reduced-motion: reduce)')
    const forced=matchMedia('(forced-colors: active)')
    const shell=document.querySelector('.app-shell')
    let timer=0,disposed=false
    function refresh(){
      timer=0
      if(disposed||!shell)return
      const enabled=optical==='standard'&&!document.hidden&&!reduced.matches&&!forced.matches
      const selectors=['.modal[open]','.bottom-dock','.hero','.sidebar:not(.open)','.panel','.signal-bar']
      const visible=node=>{
        const r=node.getBoundingClientRect()
        return r.width>20&&r.height>20&&r.top<innerHeight&&r.bottom>0&&r.right>0&&r.left<innerWidth
      }
      const desired=new Set(enabled?selectors.flatMap(s=>[...shell.querySelectorAll(s)].filter(visible)).slice(0,4):[])
      for(const node of attached.keys()){
        if(!desired.has(node)){glass.remove(node);attached.delete(node)}
      }
      const style=getComputedStyle(shell)
      const tint=style.getPropertyValue('--glass-material').trim()||'29 46 61'
      for(const node of desired){
        // Dialogs need a darker backing against busy data; keep visual labels
        // readable even at the lowest permitted material opacity.
        const alpha=node.matches('.modal')?Math.max(.78,opacity/100):opacity/100
        const options={tone:'dark',tint:'rgb('+tint+' / '+alpha+')',bezel:18,depth:24,gap:8,
                       ior:1.52,blur:blur*.115,saturate:1.28,rainbow:0,shine:.16,glow:.045,
                       rim:.8,back:.22,side:.14,light:325,shade:.07,profile:'round',canvas:false}
        const signature=JSON.stringify(options)
        if(attached.get(node)===signature)continue
        try { glass(node,options);attached.set(node,signature) }
        catch { try {glass.remove(node)}catch{} attached.delete(node) }
      }
    }
    // In particular, avoid reconstructing refraction maps every slider input.
    // CSS previews immediately; the optical layer updates after the short idle.
    schedule=()=>{ if(!disposed){clearTimeout(timer);timer=setTimeout(refresh,110)} }
    const changes=new MutationObserver(records=>{
      if(records.some(record=>record.type==='attributes'||
        [...record.addedNodes,...record.removedNodes].some(node=>node instanceof HTMLElement&&node.localName!=='lg-layer'&&!node.closest('lg-layer'))))schedule()
    })
    if(shell)changes.observe(shell,{subtree:true,childList:true,attributes:true,attributeFilter:['open','data-optical','data-theme','data-glass-opacity','data-glass-blur']})
    window.addEventListener('resize',schedule,{passive:true})
    document.addEventListener('scroll',schedule,{passive:true,capture:true})
    document.addEventListener('visibilitychange',schedule)
    reduced.addEventListener('change',schedule);forced.addEventListener('change',schedule)
    schedule()
    return ()=>{
      disposed=true;clearTimeout(timer);changes.disconnect()
      window.removeEventListener('resize',schedule)
      document.removeEventListener('scroll',schedule,true)
      document.removeEventListener('visibilitychange',schedule)
      reduced.removeEventListener('change',schedule);forced.removeEventListener('change',schedule)
      for(const node of attached.keys())glass.remove(node)
      attached.clear()
    }
  })
</script>
