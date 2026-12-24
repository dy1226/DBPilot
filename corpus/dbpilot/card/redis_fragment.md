# 驻留内存与碎片比

Redis 的 used_memory_rss 表示进程驻留内存，used_memory 反映分配器已分配内存。删除大量键后 RSS 可能没有立即下降。检查 allocator_frag_ratio、实际碎片字节和历史峰值。数据集很小时单看 mem_fragmentation_ratio 容易误判。
