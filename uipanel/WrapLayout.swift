import UIKit

func getTextWidth(_ text: String, _ fontSize: CGFloat) -> CGFloat {
  return (text as NSString).size(withAttributes: [
    .font: UIFont.systemFont(ofSize: fontSize)
  ]).width
}

func candidateGridColumns(_ width: CGFloat) -> Int {
  width >= 4 * 96 ? 4 : 3
}

func calculateLayout(_ candidates: [CandidateEntry], _ width: CGFloat, maxColumns: Int) -> [Int] {
  let columns = min(maxColumns, candidateGridColumns(width))
  return stride(from: 0, to: candidates.count, by: columns).map {
    min(columns, candidates.count - $0)
  }
}
