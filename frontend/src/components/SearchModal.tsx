import BottomSheet from "../ui/BottomSheet"
import SearchBox from "../features/search/SearchBox"

export default function SearchModal({ close }: { close: () => void }) {
  return <BottomSheet title="全局搜索" onClose={close}>
    <SearchBox close={close} />
  </BottomSheet>
}
