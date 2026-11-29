// Summarizes what the ledger says alongside the documentary attribution and exposure.
import SwiftUI

struct CaseHeaderView: View {
    let lead: LeadDetail
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(lead.title).font(Theme.ui(20, weight: .semibold))
                .fixedSize(horizontal: false, vertical: true).accessibilityAddTraits(.isHeader)
            let layout = typeSize.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: 8))
                : AnyLayout(HStackLayout(alignment: .center, spacing: 12))
            layout {
                VStack(alignment: .leading, spacing: 5) {
                    Text("On the ledger: \(lead.ledgerActors.map(\.name).joined(separator: ", ").nonEmpty ?? "No names reported")")
                        .font(Theme.ui(13)).foregroundStyle(Theme.mute).lineLimit(typeSize.isAccessibilitySize ? nil : 2)
                    if let actor = lead.namedActor {
                        HStack(alignment: .firstTextBaseline, spacing: 5) {
                            Image(systemName: "arrow.turn.down.right").font(.footnote).foregroundStyle(Theme.roseInk)
                            Text(actor.name).font(Theme.ui(17, weight: .semibold))
                        }
                        Text(["#\(actor.employeeId)", actor.title].compactMap { $0 }.joined(separator: " · "))
                            .font(Theme.ui(13)).foregroundStyle(Theme.ink2)
                    } else {
                        Text("No actor named yet").font(Theme.ui(15)).foregroundStyle(Theme.ink2)
                    }
                }.frame(maxWidth: .infinity, alignment: .leading)
                VStack(alignment: typeSize.isAccessibilitySize ? .leading : .trailing, spacing: 3) {
                    Text(Format.usd(lead.exposureAmount)).font(Theme.mono(13))
                    if let name = lead.entity.name {
                        Text(name).font(Theme.ui(12)).foregroundStyle(Theme.mute).multilineTextAlignment(.trailing)
                    }
                }
                .frame(maxWidth: typeSize.isAccessibilitySize ? nil : 123, alignment: .trailing)
            }
            .padding(12).background(Theme.paper, in: RoundedRectangle(cornerRadius: 14))
            .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(Theme.cardBorder))
        }
    }
}

private extension String {
    var nonEmpty: String? { isEmpty ? nil : self }
}
