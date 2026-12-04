import { t } from '../i18n/en'
import { Stage } from '../components/home/Stage'
import { Feature, Front, LiveBand, Newsletter, Opinion } from '../components/home/Blocks'

export default function Home() {
  return (
    <>
      <title>{`USNews7: ${t('todays7')}`}</title>
      <Stage />
      <LiveBand />
      <Front />
      <Feature />
      <Opinion />
      <Newsletter />
    </>
  )
}
