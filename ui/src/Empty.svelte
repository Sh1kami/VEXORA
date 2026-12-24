<script>
  import Icon from './Icon.svelte'
  let { icon = 'info', title, description, action = '', onclick = () => {} } = $props()
</script>
<div class="empty">
  <div class="empty-icon"><Icon name={icon} size={25}/></div>
  <h3>{title}</h3>
  <p>{description}</p>
  {#if action}<button class="button secondary" {onclick}>{action}<Icon name="arrow" size={15}/></button>{/if}
</div>
