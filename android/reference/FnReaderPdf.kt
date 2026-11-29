package io.legado.app.model

import com.tom_roush.pdfbox.pdmodel.PDDocument
import com.tom_roush.pdfbox.text.PDFTextStripper
import org.json.JSONObject
import java.io.File

/**
 * PDF → 章节（客户端代理解析）
 *
 * 依赖（yuedu-pro / yuedu-android4 的 app/build.gradle）：
 *   implementation("com.tom-roush:pdfbox-android:2.0.27.0")
 * 并且在 Application.onCreate 里初始化一次资源（字体/CMap，中文 CID 靠它）：
 *   PDFBoxResourceLoader.init(applicationContext)
 *
 * 只抽文本层：每 8 页合成一章（PDF 书页数多，一页一章会让目录爆炸）。
 * 整本无文本层（扫描件）抛 no-text-layer，服务端会转成分页图或提示先 OCR。
 * 图片不落地，v1 协议里仍是占位。
 */
object FnReaderPdf {

    private const val PAGES_PER_CHAPTER = 8

    fun parse(file: File, fallbackName: String): FnReaderEbook.Parsed {
        val doc = try {
            PDDocument.load(file)
        } catch (e: Exception) {
            throw FnReaderEbook.EbookException("corrupt", "PDF 打不开：${e.message}")
        }
        try {
            val pages = doc.numberOfPages
            if (pages <= 0) throw FnReaderEbook.EbookException("corrupt", "PDF 没有页面")

            val chapters = ArrayList<FnReaderEbook.Chapter>()
            val stripper = PDFTextStripper().apply { sortByPosition = true }
            var chars = 0
            var page = 1
            while (page <= pages) {
                val end = minOf(pages, page + PAGES_PER_CHAPTER - 1)
                stripper.startPage = page
                stripper.endPage = end
                val text = runCatching { stripper.getText(doc) }.getOrDefault("")
                val blocks = textToBlocks(text)
                chars += blocks.sumOf { it.t.length }
                val title = if (pages <= PAGES_PER_CHAPTER) fallbackName else "第 $page–$end 页"
                chapters.add(
                    FnReaderEbook.Chapter(
                        title,
                        1,
                        blocks.ifEmpty { listOf(FnReaderEbook.Block("p", "（本页无文本层，可能是扫描件）")) }
                    )
                )
                page = end + 1
            }

            // 全文只有零星几个字，基本可以判定是扫描件
            val realParagraphs = chapters.sumOf { ch -> ch.paragraphs.count { it.k == "p" && it.t.length > 20 } }
            if (realParagraphs == 0) {
                throw FnReaderEbook.EbookException("no-text-layer", "PDF 无文本层，请先 OCR 或交服务端出图")
            }

            val meta = JSONObject().apply {
                put("title", fallbackName)
                put("author", "")
            }
            runCatching { doc.documentInformation }.getOrNull()?.let { info ->
                if (!info.title.isNullOrBlank()) meta.put("title", info.title)
                if (!info.author.isNullOrBlank()) meta.put("author", info.author)
            }
            return FnReaderEbook.Parsed(meta, chapters, chars)
        } finally {
            runCatching { doc.close() }
        }
    }

    private fun textToBlocks(text: String): List<FnReaderEbook.Block> {
        if (text.isBlank()) return emptyList()
        return text.replace("\r\n", "\n").split('\n')
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .map { FnReaderEbook.Block("p", it) }
    }
}
