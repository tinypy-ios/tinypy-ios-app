import UIKit

func getTextWidth(_ text: String, _ fontSize: CGFloat) -> CGFloat {
  return (text as NSString).size(withAttributes: [
    .font: UIFont.systemFont(ofSize: fontSize)
  ]).width
}

func calculateLayout(_ candidates: [CandidateEntry], _ width: CGFloat, maxColumns: Int) -> [Int] {
  var rowItemCount = [Int]()
  var currentRowCount = 0
  var currentRowWidth: CGFloat = 0
  let minWidth = width / CGFloat(maxColumns)

  for candidate in candidates {
    let textWidth = getTextWidth(candidate.text, candidateFontSize)
    let commentWidth =
      candidate.comment.isEmpty ? 0 : getTextWidth(candidate.comment, candidateCommentFontSize)
    let itemWidth = max(max(textWidth, commentWidth) + 2 * candidateHorizontalPadding, minWidth)
    if currentRowWidth + itemWidth <= width {
      currentRowWidth += itemWidth
      currentRowCount += 1
    } else {
      if currentRowCount > 0 {
        rowItemCount.append(currentRowCount)
      }
      currentRowCount = 1
      currentRowWidth = itemWidth
    }
  }
  if currentRowCount > 0 {
    rowItemCount.append(currentRowCount)
  }
  return rowItemCount
}
